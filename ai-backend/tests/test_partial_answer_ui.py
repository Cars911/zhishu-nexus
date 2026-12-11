"""流式中途失败：已经流出来的内容不能一键清空。

真实场景：用户等了三四十秒、回答了半屏，隧道抖一下或上游 502，
前端 catch 里原本直接 `bubble.textContent = e.message` —— 半屏答案瞬间被
「网络错误，请稍后重试」顶掉。现在改为：有内容就在下面追加一行虚线标记，
没有内容才整块替换。

这里做静态护栏（真实交互靠浏览器），防止有人把这段改回「整块覆盖」。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


def test_partial_answer_kept_on_stream_error():
    src = (FRONTEND / "app.js").read_text(encoding="utf-8")
    assert "appendInterruptNote" in src
    assert "（回答中断：" in src
    # 两个失败入口（SSE error 事件、网络 catch）都要走「有内容就保留」的分支
    assert src.count("fullAnswer && fullAnswer.trim()") >= 2


def test_interrupt_note_has_style():
    css = (FRONTEND / "app.css").read_text(encoding="utf-8")
    assert ".bubble-error-note" in css
