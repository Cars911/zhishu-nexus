"""TTS 回归：主站必须加载 prefs.js，否则「语音播报」开关永远读不到。

历史 bug：settings 页把 tts 写进 localStorage，但 index.html 只引 app.js、
没引 prefs.js → app.js 里 `window.NexusPrefs` 恒为 undefined，开关形同虚设。
"""

import pathlib

FRONTEND = pathlib.Path(__file__).resolve().parents[1] / "frontend"


def _read(name: str) -> str:
    return (FRONTEND / name).read_text(encoding="utf-8")


def test_index_loads_prefs_before_app():
    html = _read("index.html")
    assert 'src="prefs.js' in html, "主站必须加载 prefs.js"
    assert html.index("prefs.js") < html.index('src="app.js'), "prefs.js 必须在 app.js 之前加载"


def test_app_reads_tts_pref_and_speaks_on_done():
    app = _read("app.js")
    assert "NexusPrefs.load().tts" in app, "done 分支要读 tts 偏好"
    assert "speakText(fullAnswer)" in app, "回答结束后要触发朗读"
    assert "SpeechSynthesisUtterance" in app
    assert "voiceschanged" in app, "语音列表异步加载时要等 voiceschanged"


def test_prefs_page_and_switch_still_wired():
    settings_html = _read("settings.html")
    settings_js = _read("settings.js")
    prefs_js = _read("prefs.js")
    assert 'id="ttsToggle"' in settings_html
    assert "ttsToggle" in settings_js
    assert "tts" in prefs_js
