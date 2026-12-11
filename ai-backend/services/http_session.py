"""线程级 ``requests`` 会话复用。

为什么要有这个模块
------------------
``requests.post(...)`` / ``requests.get(...)`` 是**一次性**调用：内部新建 Session、
新建连接、重新握手 TLS，用完就关。对国内聚合平台实测单次多花 **200~300ms**
（敏感词检测 330ms 里大头就是握手），对上游大模型 API 同理——每次对话都多付
一次握手，直接体现在首字延迟上。

这里按线程缓存一个 ``requests.Session``：同一线程的后续调用复用连接池。
**不能跨线程共享 Session**（urllib3 连接池不是线程安全的），所以用
``threading.local``；``asyncio.to_thread`` 里发请求时要用 :func:`post` / :func:`get`
这类「在目标线程里现取会话」的入口，而不是先取好会话再传进线程。

测试逃生口
----------
仓库里有十来个测试直接 ``monkeypatch.setattr(requests, "post", fake)`` 注入假响应。
:class:`CompatSession` 在检测到模块级 ``requests.post/get`` 被替换时，会**让位给补丁**，
这样测试不必知道连接池的存在。
"""
from __future__ import annotations

import threading

import requests

#: 导入时抓一份原始引用，用来判断 ``requests.post/get`` 是否被打过补丁。
_ORIGINAL_POST = requests.post
_ORIGINAL_GET = requests.get

_thread_local = threading.local()


class CompatSession:
    """复用连接池的会话；``requests.post/get`` 被 monkeypatch 时让位给补丁。"""

    __slots__ = ("_sess",)

    def __init__(self, sess: requests.Session) -> None:
        self._sess = sess

    def post(self, *args, **kwargs):
        if requests.post is not _ORIGINAL_POST:
            return requests.post(*args, **kwargs)
        return self._sess.post(*args, **kwargs)

    def get(self, *args, **kwargs):
        if requests.get is not _ORIGINAL_GET:
            return requests.get(*args, **kwargs)
        return self._sess.get(*args, **kwargs)

    def close(self) -> None:
        self._sess.close()


def session() -> CompatSession:
    """取当前线程的会话（首次调用时创建）。"""
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        raw = requests.Session()
        # 与各模块 _upstream_transport_kwargs() 的口径一致：不吃本机代理环境变量
        raw.trust_env = False
        sess = CompatSession(raw)
        _thread_local.session = sess
    return sess


def reset_sessions() -> None:
    """关闭并丢弃当前线程的会话（测试用）。"""
    sess = getattr(_thread_local, "session", None)
    if sess is not None:
        try:
            sess.close()
        finally:
            _thread_local.session = None


def post(url: str, **kwargs):
    """在**当前线程**里取会话并发起 POST（可直接交给 ``asyncio.to_thread``）。"""
    return session().post(url, **kwargs)


def get(url: str, **kwargs):
    """在**当前线程**里取会话并发起 GET。"""
    return session().get(url, **kwargs)
