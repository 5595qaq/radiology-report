"""#8 最小前端的靜態檢查（行為由瀏覽器實測，見 PR 說明）。"""

import re

from fastapi.testclient import TestClient

from app.main import WEB_DIR, app

client = TestClient(app)
WEB_FILES = [p for p in WEB_DIR.rglob("*") if p.suffix in (".html", ".js", ".css")]


def js() -> str:
    return (WEB_DIR / "app.js").read_text(encoding="utf-8")


def test_page_loads_script_and_style_from_static():
    html = client.get("/").text
    assert '<script src="/static/app.js"' in html
    assert '<link rel="stylesheet" href="/static/style.css"' in html
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_no_external_resources():
    """院內網路可能不能連外：不用 CDN、外部字型或任何外部網址（CLAUDE.md 規則 5）。"""
    for path in WEB_FILES:
        assert not re.search(r"https?://", path.read_text(encoding="utf-8")), path.name


def test_nothing_stored_in_browser():
    """原勾選表只暫存在分頁記憶體，關閉即消失（spec「資料儲存」）。"""
    for path in WEB_FILES:
        text = path.read_text(encoding="utf-8")
        for api in ("localStorage", "sessionStorage", "indexedDB", "document.cookie"):
            assert api not in text, f"{path.name} 使用 {api}"


def test_copy_uses_clipboard_api_with_exec_command_fallback():
    """http://<IP> 開啟時 navigator.clipboard 不可用，改用 execCommand('copy')（spec「部署架構」）。"""
    code = js()
    assert "navigator.clipboard.writeText" in code
    assert "isSecureContext" in code
    assert 'execCommand("copy")' in code


def test_fallback_copy_keeps_crlf():
    """textarea 的值會把換行正規化成 LF；備用方案在 copy 事件中直接放入原文（含 CRLF）。"""
    code = js()
    assert 'clipboardData.setData("text/plain", text)' in code


def test_page_uses_the_api():
    code = js()
    for path in ("/api/lung-form/options", "/api/lung-form", "/api/lung-form/parse", "/api/lung-form/revise"):
        assert f'"{path}"' in code


def test_web_files_are_utf8_without_bom():
    for path in WEB_FILES:
        assert not path.read_bytes().startswith(b"\xef\xbb\xbf"), path.name


def test_copy_disabled_while_preview_outdated():
    """改了勾選、新結果還沒回來前不能複製，避免貼上舊的輸出。"""
    code = js()
    schedule = code[code.index("function schedule()"):code.index("// ---------- 修訂分期")]
    assert "currentText = null" in schedule and '$("copy").disabled = true' in schedule


def test_editing_pasted_original_requires_reload():
    """貼上框改了內容就要重新讀入，避免沿用前一位病人的原勾選表。"""
    code = js()
    assert '$("original").addEventListener("input"' in code


def test_load_original_ignores_stale_paste():
    """讀入途中貼上框又被改過：不採用舊內容。"""
    code = js()
    load = code[code.index("async function loadOriginal()"):code.index("// ---------- 複製")]
    assert '$("original").value !== text' in load
    assert '$("copy").disabled = true' in load
