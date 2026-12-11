"""外部对话分享链接的安全抓取与正文清洗。

这个模块只做两件事：
1. 在真正发出请求之前，把 URL 关进「HTTPS + 域名白名单 + 公网 DNS」三重笼子；
2. 用 httpx 抓回 HTML，再用 BeautifulSoup 把广告、导航、按钮等 UI 噪声剥掉。

安全边界刻意做得比“域名白名单”更窄：不跟随任意重定向、限制端口和响应体大小、
拒绝解析到内网/回环地址的域名。这样即使白名单域名被 DNS 污染，也不会把请求
带进内网。抓取失败时由路由层统一降级，不在这里返回半截内容。
"""
from __future__ import annotations

import html as html_lib
import ipaddress
import json
import re
import socket
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Comment, Tag

# 只允许用户明确点名的三家平台的官方域名。不要改成“后缀匹配”或 allowlist 文件，
# 否则一个被篡改的配置文件就会变成 SSRF 的入口。
# Kimi 新旧分享域名都保留：moonshot.cn 是历史域名，kimi.com 是当前的 share 域名。
ALLOWED_HOSTS = frozenset({
    "kimi.moonshot.cn",
    "kimi.com",
    "www.kimi.com",
    "chat.deepseek.com",
    "chatglm.cn",
})

TIMEOUT_SECONDS = 5.0
MAX_URL_LENGTH = 2048
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# DeepSeek 的分享 JSON 自带思考过程，体积通常比正文大 2~5 倍；单独给一个上限，
# 不把网页抓取的 2 MB 限制套到结构化接口上。
MAX_SHARE_API_BYTES = 8 * 1024 * 1024
MAX_CONTENT_CHARS = 100_000
MIN_CONTENT_CHARS = 40
MIN_UPLOAD_CHARS = 10
MAX_REDIRECTS = 3
MAX_UPLOAD_BYTES = 2 * 1024 * 1024

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_ANTI_BOT_STATUSES = frozenset({403, 503, 429})

# DeepSeek 分享页由前端二次渲染，HTML 里只有 og:description 的一小段摘要。
# 前端 bundle 实际请求的是这个公开 JSON 接口；这是该平台自己的数据结构，
# 固定到官方域名并只允许 /share/<id> 形态，避免把任意 URL 带进请求。
_DEEPSEEK_SHARE_PATH_RE = re.compile(r"/share/([A-Za-z0-9_-]{4,80})/?")
_DEEPSEEK_SHARE_API_URL = "https://chat.deepseek.com/api/v0/share/content"
_DEEPSEEK_ROLE_FRAGMENTS = {
    "USER": frozenset({"REQUEST"}),
    "ASSISTANT": frozenset({"RESPONSE"}),
}

# 这些标签在分享页里几乎全是壳或广告，正文提取前直接删除。
_NOISE_TAGS = (
    "script", "style", "noscript", "iframe", "svg", "canvas", "template",
    "nav", "header", "footer", "aside", "form", "button", "input",
    "textarea", "select", "option", "dialog",
)
_NOISE_SELECTORS = (
    "[role='navigation']", "[role='banner']", "[role='contentinfo']",
    "[aria-hidden='true']", ".ad", ".ads", ".advert", ".advertisement",
    "[class*='advert']", "[class*='banner']", "[class*='cookie']",
    "[class*='sidebar']", "[class*='toolbar']", "[class*='share-bar']",
)

# 优先找真正装对话的容器；找不到再退回 main/article/body。
_ROOT_SELECTORS = (
    "main", "article", "[role='main']",
    "[data-testid*='conversation']", "[data-testid*='chat']",
    "[class*='conversation']", "[class*='chat-container']",
    "[class*='chat-content']", "[class*='message-list']",
)

_MESSAGE_SELECTORS = (
    "[data-message-author-role]", "[data-role='user']", "[data-role='assistant']",
    "[data-role='ai']", "[class*='message']", "[class*='Message']",
    "[class*='chat-item']", "[class*='conversation-item']",
    "[class*='bubble']", "[class*='turn']",
)

# 分享页里反复出现的 UI 文案。整行完全匹配才删，避免误伤正文里的“分享”二字。
_UI_LINE_RE = re.compile(
    r"^(登录|注册|登录/注册|打开\s*App|下载\s*App|下载客户端|分享|复制链接|"
    r"复制|举报|反馈|更多|发送|停止生成|重新生成|新对话|新建对话|历史对话|"
    r"相关推荐|广告|赞助|版权所有|免责声明|用户协议|隐私政策|服务协议|"
    r"京ICP备?\d*号?|沪ICP备?\d*号?|粤ICP备?\d*号?|京公网安备\s*\d*号?|"
    r"关注|点赞|收藏|评论|转发|二维码|扫码|微信|微博|QQ|客服|帮助|设置|"
    r"首页|返回|上一条|下一条|用户|助手|You|Assistant|AI|Human)$",
    re.IGNORECASE,
)

_ANTIBOT_TEXT_MARKERS = (
    "cf-browser-verification", "challenge-platform", "正在验证您的浏览器",
    "请完成验证", "安全验证", "访问验证", "verify you are human",
    "enable javascript and cookies", "just a moment",
)


class ShareImportError(Exception):
    """导入失败的基类；路由层据此映射成对用户友好的 JSON。"""

    code = 400


class InvalidShareURL(ShareImportError):
    code = 400


class UnsafeTarget(ShareImportError):
    code = 400


class FetchTimeout(ShareImportError):
    code = 504


class FetchFailure(ShareImportError):
    code = 502


class AntiBotProtection(ShareImportError):
    code = 403


class EmptyConversation(ShareImportError):
    code = 403


@dataclass(frozen=True)
class ShareTarget:
    url: str
    host: str


@dataclass
class ParsedConversation:
    title: str
    content: str
    message_count: int
    source_url: str = ""
    source_host: str = ""
    preview: str = ""

    def __post_init__(self) -> None:
        if not self.preview:
            self.preview = re.sub(r"\s+", " ", self.content).strip()[:180]


def _assert_public_dns(host: str) -> None:
    """拒绝解析到内网/回环/链路本地/保留地址的域名。

    域名白名单只能挡住字面上的 ``127.0.0.1``，挡不住被污染或恶意配置的 DNS。
    在发请求前先解析一次，任何一条解析结果不是公网地址就整体拒绝。
    """
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeTarget("域名无法解析，已拒绝抓取") from exc

    ips: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            ips.add(ipaddress.ip_address(str(sockaddr[0])))
        except ValueError:
            raise UnsafeTarget("域名解析结果非法，已拒绝抓取")
    if not ips:
        raise UnsafeTarget("域名没有可用的公网解析地址，已拒绝抓取")
    for ip in ips:
        if not ip.is_global:
            raise UnsafeTarget(f"目标域名解析到非公网地址 {ip}，已拒绝抓取")


def validate_share_url(raw_url: str) -> ShareTarget:
    """校验分享链接；不通过就抛异常，绝不把原始 URL 交给 httpx。"""
    raw = (raw_url or "").strip()
    if not raw:
        raise InvalidShareURL("分享链接不能为空")
    if len(raw) > MAX_URL_LENGTH:
        raise InvalidShareURL("分享链接过长")
    if any(ch in raw for ch in ("\r", "\n", "\t", "\x00")):
        raise InvalidShareURL("分享链接包含非法控制字符")

    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise InvalidShareURL("分享链接格式不正确") from exc

    if parts.scheme.lower() != "https":
        raise InvalidShareURL("仅允许 https:// 分享链接")
    if parts.username or parts.password:
        raise InvalidShareURL("分享链接不允许包含用户名或密码")
    host = (parts.hostname or "").lower()
    if not host:
        raise InvalidShareURL("分享链接缺少域名")
    if host.endswith("."):
        raise InvalidShareURL("分享链接域名格式不正确")
    if port not in (None, 443):
        raise InvalidShareURL("分享链接只允许使用 443 端口")

    # 先识字面 IP，再查白名单；两者顺序不能反，否则会先暴露“这个 IP 不在白名单”。
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise UnsafeTarget("禁止访问 IP 地址")

    if not re.fullmatch(r"[a-z0-9.-]+", host):
        raise InvalidShareURL("分享链接域名格式不正确")
    if host not in ALLOWED_HOSTS:
        raise UnsafeTarget("仅允许 Kimi、DeepSeek、智谱的官方分享域名")

    _assert_public_dns(host)
    return ShareTarget(url=raw, host=host)


def _browser_headers(host: str) -> dict[str, str]:
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Referer": f"https://{host}/",
        "DNT": "1",
    }


def _read_limited_response(response: httpx.Response) -> str:
    """读取响应体并限制大小，避免超大页面把进程内存打满。"""
    content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type and not (
        content_type.startswith("text/")
        or content_type in {"application/xhtml+xml", "application/xml"}
    ):
        raise FetchFailure("目标链接不是可解析的网页")

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise FetchFailure("目标页面超过 2 MB，已停止抓取")
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body:
        raise EmptyConversation("目标页面没有返回内容")

    encoding = response.encoding or "utf-8"
    try:
        return body.decode(encoding, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _read_limited_json(response: httpx.Response) -> object:
    """读取 JSON 接口响应，允许思考内容导致的大体积，但仍设硬上限。"""
    content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type and not (
        content_type == "application/json" or content_type.endswith("+json")
    ):
        raise FetchFailure("分享接口返回的不是 JSON")

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > MAX_SHARE_API_BYTES:
            raise FetchFailure("分享数据超过 8 MB，已停止抓取")
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body:
        raise EmptyConversation("分享接口没有返回内容")
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except (TypeError, ValueError) as exc:
        raise FetchFailure("分享接口返回了无法解析的 JSON") from exc


def _deepseek_share_id(target: ShareTarget) -> Optional[str]:
    """只识别 chat.deepseek.com/share/<id>，其他 DeepSeek 页面继续走 HTML。"""
    if target.host != "chat.deepseek.com":
        return None
    match = _DEEPSEEK_SHARE_PATH_RE.fullmatch(urlsplit(target.url).path)
    return match.group(1) if match else None


def _parse_deepseek_share(payload: object, target: ShareTarget) -> ParsedConversation:
    """把 DeepSeek 分享接口的 messages/fragments 转成统一的用户/助手文本。"""
    if not isinstance(payload, dict):
        raise FetchFailure("分享接口返回结构异常")
    if payload.get("code") not in (0, "0", None):
        raise FetchFailure(f"分享接口返回错误码 {payload.get('code')}")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise FetchFailure("分享接口缺少 data")
    if data.get("biz_code") not in (0, "0", None):
        raise FetchFailure(f"分享接口返回业务错误码 {data.get('biz_code')}")

    biz = data.get("biz_data")
    if not isinstance(biz, dict):
        raise FetchFailure("分享接口缺少 biz_data")
    messages = biz.get("messages")
    if not isinstance(messages, list) or not messages:
        raise EmptyConversation("分享里没有可导入的对话消息")

    lines: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").upper()
        allowed_types = _DEEPSEEK_ROLE_FRAGMENTS.get(role)
        if not allowed_types:
            continue
        fragments = message.get("fragments")
        if not isinstance(fragments, list):
            continue
        texts: list[str] = []
        for fragment in fragments:
            if not isinstance(fragment, dict):
                continue
            if str(fragment.get("type") or "").upper() not in allowed_types:
                continue
            content = fragment.get("content")
            if isinstance(content, str) and content.strip():
                texts.append(re.sub(r"\r\n?", "\n", content).strip())
        if not texts:
            continue
        prefix = "用户：" if role == "USER" else "助手："
        lines.append(prefix + "\n".join(texts))

    content = "\n\n".join(lines).strip()
    if len(content) < MIN_CONTENT_CHARS:
        raise EmptyConversation("分享正文为空或没有可读取的消息")

    title = _clean_title(str(biz.get("title") or ""))
    if title.lower() in {"shared conversation", "shared chat", "deepseek"}:
        title = "导入的对话"
    if len(content) > MAX_CONTENT_CHARS:
        content = content[:MAX_CONTENT_CHARS].rstrip() + "\n\n（内容过长，已截断）"

    return ParsedConversation(
        title=title,
        content=content,
        message_count=len(lines),
        source_url=target.url,
        source_host=target.host,
        preview=re.sub(r"\s+", " ", content).strip()[:180],
    )


def _fetch_deepseek_share(
    target: ShareTarget,
    share_id: str,
    client: Optional[httpx.Client] = None,
) -> ParsedConversation:
    """调用 DeepSeek 自己的公开分享 JSON 接口，避免解析前端壳页面。"""
    headers = {
        **_browser_headers(target.host),
        "Accept": "application/json, text/plain, */*",
        "Referer": f"https://chat.deepseek.com/share/{share_id}",
    }
    deadline = time.monotonic() + TIMEOUT_SECONDS
    own_client = client is None
    if own_client:
        client = httpx.Client(
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
        )

    try:
        assert client is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchTimeout("抓取超时，请稍后重试或下载对话文件后上传")
        with client.stream(
            "GET",
            _DEEPSEEK_SHARE_API_URL,
            params={"share_id": share_id},
            headers=headers,
            timeout=remaining,
        ) as response:
            status = response.status_code
            if status in _ANTI_BOT_STATUSES:
                raise AntiBotProtection()
            if status >= 400:
                raise FetchFailure(f"分享接口返回 HTTP {status}")
            return _parse_deepseek_share(_read_limited_json(response), target)
    except httpx.TimeoutException as exc:
        raise FetchTimeout("抓取超时，请稍后重试或下载对话文件后上传") from exc
    except httpx.HTTPError as exc:
        raise FetchFailure("分享接口连接失败") from exc
    finally:
        if own_client and client is not None:
            client.close()


def fetch_html(target: ShareTarget | str, client: Optional[httpx.Client] = None) -> tuple[str, str]:
    """抓取白名单页面，返回 ``(html, final_url)``。

    ``follow_redirects`` 必须关闭。分享链接常见的短链跳转由本函数手动处理，
    每一跳都重新走 ``validate_share_url``，避免 302 把请求带到内网。
    """
    current = validate_share_url(target.url if isinstance(target, ShareTarget) else target)
    headers = _browser_headers(current.host)
    deadline = time.monotonic() + TIMEOUT_SECONDS
    own_client = client is None
    if own_client:
        client = httpx.Client(
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
        )

    try:
        assert client is not None
        for _ in range(MAX_REDIRECTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchTimeout("抓取超时，请稍后重试或下载对话文件后上传")
            with client.stream("GET", current.url, headers=headers, timeout=remaining) as response:
                status = response.status_code
                if status in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise FetchFailure("目标站点返回了无效跳转")
                    next_url = urljoin(str(response.url), location)
                    current = validate_share_url(next_url)
                    headers["Referer"] = f"https://{current.host}/"
                    continue
                if status in _ANTI_BOT_STATUSES:
                    raise AntiBotProtection()
                if status >= 400:
                    raise FetchFailure(f"目标站点返回 HTTP {status}")
                return _read_limited_response(response), str(response.url)

        raise FetchFailure("目标站点跳转次数过多")
    except httpx.TimeoutException as exc:
        raise FetchTimeout("抓取超时，请稍后重试或下载对话文件后上传") from exc
    except httpx.HTTPError as exc:
        raise FetchFailure("目标站点连接失败") from exc
    finally:
        if own_client and client is not None:
            client.close()


def _clean_title(raw: str) -> str:
    title = re.sub(r"\s+", " ", html_lib.unescape(raw or "")).strip()
    if not title:
        return "导入的对话"
    # 去掉 “ - Kimi”“ | DeepSeek” 这类站点后缀，但不把标题里正常出现的词删掉。
    title = re.sub(
        r"\s*(?:[-–—|｜]\s*)?(?:Kimi|Moonshot|DeepSeek|智谱清言|智谱|ChatGLM)\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    return (title or "导入的对话")[:160]


def _is_antibot_page(soup: BeautifulSoup, raw_html: str) -> bool:
    lower_html = raw_html[:300_000].lower()
    if any(marker in lower_html for marker in _ANTIBOT_TEXT_MARKERS):
        visible = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).lower()
        # 只有页面几乎没正文时才认定是验证页，避免正常文章里提到“安全验证”被误杀。
        return len(visible) < 300 or any(
            marker in visible for marker in ("请完成验证", "访问验证", "正在验证您的浏览器")
        )
    return False


def _clean_lines(raw_text: str) -> list[str]:
    lines: list[str] = []
    for line in str(raw_text or "").replace("\xa0", " ").splitlines():
        line = re.sub(r"[ \t\f\v]+", " ", line).strip()
        if not line:
            continue
        if _UI_LINE_RE.fullmatch(line):
            continue
        if len(line) == 1 and not re.match(r"[\u4e00-\u9fff0-9]", line):
            continue
        if lines and lines[-1] == line:
            continue
        lines.append(line)
    return lines


def _node_text(node: Tag) -> str:
    return "\n".join(_clean_lines(node.get_text("\n", strip=True))).strip()


def _role_for(node: Tag) -> str:
    # 消息角色常常挂在外层 .message 上，而真正取文本的是内层 .bubble；
    # 因此向上看几层，别只检查当前节点。
    current: Optional[Tag] = node
    for _ in range(6):
        if current is None:
            break
        for attr in ("data-message-author-role", "data-role", "data-author"):
            value = (current.get(attr) or "").strip().lower()
            if value in {"user", "human"}:
                return "user"
            if value in {"assistant", "ai", "bot", "model"}:
                return "assistant"
        classes = " ".join(current.get("class") or []).lower()
        if re.search(r"(^|[-_ ])(user|human)([-_ ]|$)", classes):
            return "user"
        if re.search(r"(^|[-_ ])(assistant|ai|bot|model)([-_ ]|$)", classes):
            return "assistant"
        parent = current.parent
        current = parent if isinstance(parent, Tag) else None
    return ""


def _message_nodes(root: Tag) -> list[Tag]:
    candidates: list[Tag] = []
    seen: set[int] = set()
    for selector in _MESSAGE_SELECTORS:
        for node in root.select(selector):
            if id(node) in seen:
                continue
            seen.add(id(node))
            if _node_text(node):
                candidates.append(node)

    # 外层容器会包含内层气泡；只保留最内层，避免同一句话被提取两遍。
    leaf_nodes: list[Tag] = []
    for node in candidates:
        is_ancestor_of_other = any(
            node is not other and node in other.parents
            for other in candidates
        )
        if not is_ancestor_of_other:
            leaf_nodes.append(node)
    return leaf_nodes


def _choose_content_root(soup: BeautifulSoup) -> Tag:
    body = soup.body or soup
    roots: list[Tag] = []
    for selector in _ROOT_SELECTORS:
        roots.extend(soup.select(selector))
    if not roots:
        return body

    def score(node: Tag) -> tuple[int, int]:
        text_len = len(node.get_text(" ", strip=True))
        return (len(_message_nodes(node)), text_len)

    candidates = [root for root in roots if len(root.get_text(" ", strip=True)) >= MIN_CONTENT_CHARS]
    if not candidates:
        return body
    return max(candidates, key=score)


def parse_share_html(raw_html: str) -> ParsedConversation:
    """从 HTML 提取对话正文，去掉 UI/广告；提取不到有效文本就抛降级异常。"""
    if not raw_html or not raw_html.strip():
        raise EmptyConversation("页面没有可解析的文本")

    soup = BeautifulSoup(raw_html, "html.parser")
    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    if _is_antibot_page(soup, raw_html):
        raise AntiBotProtection()

    title_el = soup.find("title")
    title = _clean_title(title_el.get_text(" ", strip=True) if title_el else "")

    for tag in soup.find_all(_NOISE_TAGS):
        tag.decompose()
    for selector in _NOISE_SELECTORS:
        for tag in soup.select(selector):
            tag.decompose()

    root = _choose_content_root(soup)
    nodes = _message_nodes(root)

    lines: list[str] = []
    message_count = 0
    if nodes:
        for node in nodes:
            text = _node_text(node)
            if not text:
                continue
            role = _role_for(node)
            if role == "user" and not re.match(r"^(用户|User)\s*[:：]", text, re.IGNORECASE):
                text = f"用户：{text}"
            elif role == "assistant" and not re.match(r"^(助手|AI|Assistant)\s*[:：]", text, re.IGNORECASE):
                text = f"助手：{text}"
            lines.append(text)
            message_count += 1
    else:
        # 没有可靠的消息节点时退回整段正文。此时宁可多保留一点文本，也不要把
        # 正常分享页误判成动态渲染；最后由最小长度和 UI 过滤兜底。
        lines = _clean_lines(root.get_text("\n", strip=True))
        message_count = len(lines)

    content = "\n".join(lines).strip()
    if not nodes and len(lines) < 2:
        # 单行“加载中 / 请稍候”之类通常是 JS 壳，不是对话正文。
        raise EmptyConversation("页面正文为空或由 JS 动态渲染")
    if len(content) < MIN_CONTENT_CHARS:
        raise EmptyConversation("页面正文为空或由 JS 动态渲染")

    if len(content) > MAX_CONTENT_CHARS:
        content = content[:MAX_CONTENT_CHARS].rstrip() + "\n\n（内容过长，已截断）"

    return ParsedConversation(
        title=title,
        content=content,
        message_count=max(message_count, 1),
        preview=re.sub(r"\s+", " ", content).strip()[:180],
    )


def _decode_upload(data: bytes) -> str:
    if len(data) > MAX_UPLOAD_BYTES:
        raise FetchFailure("文件超过 2 MB")
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _json_messages(obj: object) -> list[str]:
    if isinstance(obj, dict):
        for key in ("messages", "conversation", "conversations", "data"):
            value = obj.get(key)
            if isinstance(value, list):
                return _json_messages(value)
        return []
    if not isinstance(obj, list):
        return []
    lines: list[str] = []
    for item in obj:
        if not isinstance(item, dict):
            continue
        content = item.get("content", item.get("text", item.get("message")))
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        if not isinstance(content, str) or not content.strip():
            continue
        role = str(item.get("role", item.get("from", ""))).lower()
        prefix = "用户：" if role in {"user", "human"} else "助手：" if role in {"assistant", "ai", "bot"} else ""
        lines.append(prefix + content.strip())
    return lines


def parse_uploaded_file(filename: str, data: bytes) -> ParsedConversation:
    """解析用户直接上传的文本/JSON 对话文件。"""
    text = _decode_upload(data)
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix in {".json", ".jsonl"}:
        lines: list[str] = []
        if suffix == ".json":
            try:
                lines = _json_messages(json.loads(text))
            except json.JSONDecodeError:
                lines = []
        else:
            for line in text.splitlines():
                try:
                    lines.extend(_json_messages(json.loads(line)))
                except json.JSONDecodeError:
                    continue
        if lines:
            text = "\n".join(lines)

    content = "\n".join(_clean_lines(text)).strip()
    if len(content) < MIN_UPLOAD_CHARS:
        raise EmptyConversation("文件里没有足够的对话文本")
    if len(content) > MAX_CONTENT_CHARS:
        content = content[:MAX_CONTENT_CHARS].rstrip() + "\n\n（内容过长，已截断）"

    title = _clean_title(filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].rsplit(".", 1)[0])
    return ParsedConversation(
        title=title or "上传的对话",
        content=content,
        message_count=max(len([line for line in content.splitlines() if line.strip()]), 1),
        source_host="file",
    )


def fetch_and_parse(url: str, client: Optional[httpx.Client] = None) -> ParsedConversation:
    """完整流程：校验 URL → 优先走平台 JSON 接口 → HTML 兜底 → 清洗正文。"""
    target = validate_share_url(url)
    share_id = _deepseek_share_id(target)
    if share_id:
        try:
            return _fetch_deepseek_share(target, share_id, client=client)
        except (AntiBotProtection, EmptyConversation, FetchFailure, FetchTimeout):
            # 接口不可用时仍保留网页兜底，不能让 DeepSeek 的解析路径比旧逻辑更窄。
            pass

    html, final_url = fetch_html(target, client=client)
    parsed = parse_share_html(html)
    parsed.source_url = final_url
    parsed.source_host = urlsplit(final_url).hostname or ""
    return parsed
