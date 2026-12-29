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


# ---------- 自由文字報告（web/report.js） ----------

def report_js() -> str:
    return (WEB_DIR / "report.js").read_text(encoding="utf-8")


def test_report_page_loads_after_app_js():
    """report.js 沿用 app.js 的 copyText，必須在 app.js 之後載入。"""
    html = client.get("/").text
    assert html.index('src="/static/app.js"') < html.index('src="/static/report.js"')
    assert client.get("/static/report.js").status_code == 200


def test_report_page_uses_the_api():
    code = report_js()
    for path in ("/api/drafts", "/api/drafts/", "/api/report/compose", "/api/report/check", "/api/report/options"):
        assert f'"{path}' in code or f"`{path}" in code, path


def test_report_copy_uses_crlf():
    """報告框（textarea）的換行是 LF，複製前轉成 CRLF（CLAUDE.md 規則 3）。"""
    code = report_js()
    assert 'replace(/\\r\\n|\\r|\\n/g, "\\r\\n")' in code
    assert "copyText(reportText())" in code


def test_report_copy_disabled_until_draft_finished_and_keywords_unchanged():
    """LLM 還沒完成、或關鍵字改過還沒重新產生時不能複製，避免貼上未完成或舊的草稿。"""
    code = report_js()
    update = code[code.index("function updateCopy()"):code.index("async function onCopy()")]
    assert "finished()" in update and "!keywordsChanged()" in update
    assert 'el("report-copy").disabled = !ready' in update


def test_report_does_not_overwrite_doctor_edits():
    """醫師改過報告後才回來的新草稿不直接覆蓋，改為提示「以最新草稿取代」。"""
    code = report_js()
    compose = code[code.index("async function compose()"):code.index("function setReport(")]
    assert "pendingText = text" in compose
    assert 'el("report-update").hidden = false' in compose


def test_report_ignores_stale_responses():
    """重新產生或清除後，舊的輪詢與組合結果作廢。"""
    code = report_js()
    assert "seq !== draftSeq" in code[code.index("async function poll("):]
    assert "seq !== composeSeq" in code


def test_report_lost_draft_cannot_be_copied():
    """伺服器找不到草稿（重啟或逾時）時，報告仍是關鍵字原文，不能複製。"""
    code = report_js()
    finished = code[code.index("function finished()"):code.index("function renderDraft()")]
    assert "!draft.lost" in finished
    assert "draft.lost = true" in code


def test_report_generate_guarded_while_running():
    """產生中按 Ctrl+Enter 不可重複送出（每次都會佔用共用的 LLM 佇列）。"""
    code = report_js()
    gen = code[code.index("async function generate("):code.index("async function poll(")]
    assert 'if (el("generate").disabled && !answered) return' in gen


def test_report_listeners_before_fields_fetch():
    """欄位清單還沒載入時，輸入與按鈕也要能用。"""
    code = report_js()
    init = code[code.index("async function init()"):]
    assert init.index('addEventListener("click", () => generate())') < init.index('request("/api/report/options")')


def test_report_clear_confirms_when_edited():
    code = report_js()
    clear = code[code.index("function clearAll()"):code.index("async function init()")]
    assert "edited" in clear and "window.confirm" in clear


def test_report_attach_lung_form_sends_selections_not_text():
    """勾選表一律由後端依勾選結果產生，前端只送勾選（app.js 的 readForm）。"""
    code = report_js()
    assert "lung_form" in code and "readForm()" in code
    html = client.get("/").text
    assert 'id="attach-lung-form"' in html


def test_report_attach_disabled_in_revise_mode():
    """修訂分期的勾選表要和原版一起貼，不從自由文字附上。"""
    code = report_js()
    assert 'mode === "revise"' in code


def test_report_recompose_when_lung_form_changes():
    code = report_js()
    assert 'el("form").addEventListener' in code


def test_report_clear_also_clears_lung_form():
    """換下一位病人時，不可把上一位的勾選表附上去：全部清除也清掉勾選表分頁的勾選並取消附上。"""
    code = report_js()
    clear = code[code.index("function clearAll()"):code.index("async function init()")]
    assert 'el("attach-lung-form").checked = false' in clear
    assert "fillForm({})" in clear


def test_report_copy_disabled_while_newer_draft_pending():
    """醫師改過報告後又有新的組合結果（勾選表改了、LLM 完成）：取代或保留之前不能複製，避免貼上舊的勾選表。"""
    code = report_js()
    update = code[code.index("function updateCopy()"):code.index("async function onCopy()")]
    assert "pendingText === null" in update
    html = client.get("/").text
    assert 'id="report-keep"' in html


def test_report_apply_rechecks_copy():
    """按「以最新草稿取代」後要重新判斷能否複製（否則一直停用）。"""
    code = report_js()
    set_report = code[code.index("function setReport("):code.index("function resetReport()")]
    assert "updateCopy()" in set_report


def test_report_has_no_format_picker_and_help_always_visible():
    """統一格式：不用選格式，沒寫「格式:」就用 U；關鍵字寫法一直看得到（不只放在 placeholder，打字就消失）。"""
    html = client.get("/").text
    assert "format-picker" not in html and "格式: A" not in html
    assert 'id="keyword-help"' in html and 'id="insert-example"' in html
    code = report_js()
    assert 'const UNIFIED = "U"' in code and "return UNIFIED" in code
    assert "pickFormat" not in code and "format-options" not in code


def test_report_contrast_choice_has_no_default():
    """顯影劑由醫師點選：只有醫師選過的值才勾選。"""
    code = report_js()
    choices = code[code.index("function renderQuestion("):code.index("async function answer(")]
    assert 'option("radio", c.value, c.label, q.value === c.value)' in choices


def test_report_warnings_quote_the_line_instead_of_its_number():
    """醫師不必數行號：提醒中的「第 n 行」在瀏覽器換成那一行的文字（伺服器不回填輸入內容）。"""
    code = report_js()
    compose = code[code.index("async function compose()"):code.index("function setReport(")]
    assert "(data.warnings || []).map(quoteLines)" in compose


def test_report_forgets_answers_for_next_report():
    """換下一份時清掉答案與顯影劑、檢查目的，重新提問，避免用到上一位病人的。"""
    code = report_js()
    forget = code[code.index("function forgetAnswers("):code.index("function isNextReport(")]
    assert "delete answers[id]" in forget and "f.asked" in forget
    gen = code[code.index("async function generate("):code.index("async function poll(")]
    assert "if (!answered && isNextReport(keywords)) forgetAnswers();" in gen
    clear = code[code.index("function clearAll()"):code.index("async function init()")]
    assert "forgetAnswers()" in clear


def test_report_clear_restores_fields_and_help():
    """清除後，統一格式的欄位要清空並再次出現；與後端一樣只看同一行；載入失敗停用範例。"""
    code = report_js()
    clear = code[code.index("function clearAll()"):code.index("async function init()")]
    assert clear.index("replaceChildren()") < clear.index("renderFields()") and "syncHelp()" in clear
    assert "[ \\t]*([A-Ea-e])" in code
    assert 'el("insert-example").disabled = true' in code


def test_lung_form_text_inputs():
    """Imaging Protocol、Location Other、6. Other findings 都有輸入欄位，讀取與帶入（修訂分期）都包含。"""
    html = client.get("/").text
    for id_ in ("protocol", "location-other", "other-findings"):
        assert f'id="{id_}"' in html
    code = js()
    read = code[code.index("function readForm()"):code.index("function fillForm(")]
    fill = code[code.index("function fillForm("):code.index("// ---------- 預覽")]
    for field in ("protocol", "location_other", "other_findings"):
        assert field in read and field in fill


def test_report_fields_show_example_and_usage():
    """格式欄位旁的範例與「報告中會寫成」一直看得到（不只放在 placeholder）。"""
    code = report_js()
    render = code[code.index("function renderFields()"):code.index("// ---------- 格式選擇與關鍵字寫法")]
    assert "f.example" in render and "f.usage" in render
    assert "field-hint" in render
    assert "if (f.example)" in render        # 沒有範例的欄位（Clinical Information）不顯示「例：」
    assert "f.multiline" in render and 'querySelectorAll("input, textarea")' in render


def test_report_format_line_accepts_fullwidth_like_backend():
    """後端接受「格式：Ａ」（全形英數），前端判斷格式（顯示要另外填的欄位、同步選項）也要接受。"""
    report = (WEB_DIR / "report.js").read_text(encoding="utf-8")
    fmt = report[report.index("function formatOf("):]
    fmt = fmt[:fmt.index("\n  }\n")]
    assert "\\uFF01-\\uFF5E" in fmt and "0xFEE0" in fmt and "\\u3000" in fmt


def test_keyword_help_explains_where_differential_ends():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    help_row = html[html.index("<code>R/O</code>"):]
    help_row = help_row[:help_row.index("</td>")]
    for word in ("rule out", "DDx", "D/D", "differential", "分號", "大小", "stable"):
        assert word in help_row, word


def test_keyword_help_says_one_finding_per_other_line():
    """不同發現寫在同一行 other 會被當成同一項，Impression 寫成一條（例如 calcification with … plate）。"""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    row = html[html.index("<tr><th>other</th>"):]
    row = row[:row.index("</tr>")]
    assert "同一行" in row and "Impression" in row
    assert row.count("<code>other:") >= 2      # 範例示範兩個發現分兩行


def test_report_field_edit_blocks_copy_until_recomposed():
    """code review：欄位剛改、新結果還沒回來時，不能複製舊的報告。"""
    code = report_js()
    handler = code[code.index('el("report-fields").addEventListener'):code.index('el("report-text").addEventListener')]
    assert handler.index("composeOk = false") < handler.index("setTimeout(compose")
    assert "updateCopy()" in handler


def test_report_warns_when_fields_carried_over_to_new_draft():
    """code review：換關鍵字重新產生時，欄位沿用上一份的內容要提醒，避免帶入上一位病人的病史。"""
    code = report_js()
    gen = code[code.index("async function generate("):code.index("async function poll(")]
    assert "markCarried(keywords)" in gen
    compose = code[code.index("async function compose()"):code.index("function setReport(")]
    assert "carriedWarnings(format)" in compose
    clear = code[code.index("function clearAll()"):code.index("async function init()")]
    assert "carried.clear()" in clear and "lastKeywords = null" in clear
    # 全部正常時關鍵字都是空的，兩位病人的關鍵字相同也要提醒；複製過也算換下一份
    mark = code[code.index("function markCarried("):code.index("function carriedWarnings(")]
    assert "isNextReport(keywords)" in mark
    rule = code[code.index("function isNextReport("):code.index("function markCarried(")]
    assert "copied" in rule and "!keywords.trim()" in rule


def test_quick_choice_answers_the_question():
    code = report_js()
    body = code[code.index("function renderQuestion(q)"):code.index("async function answer(")]
    assert "answer(q, q.quick[0])" in body and "q.quick[1]" in body


# ---------- 自動勾選肺癌勾選表（F9） ----------

def test_prefill_only_when_attached_and_not_revising():
    code = report_js()
    body = code[code.index("async function prefillAndCompose()"):code.index("function showNotes(")]
    assert '!el("attach-lung-form").checked || mode === "revise"' in body
    assert '"/api/lung-form/prefill"' in body


def test_prefill_keeps_manual_ticks_and_blocks_copy_while_loading():
    """醫師改過的欄位不自動更改；新的勾選回來前不能複製。"""
    code = report_js()
    body = code[code.index("async function prefillAndCompose()"):code.index("function showNotes(")]
    assert "next[group] = current[group]" in body
    assert "seq !== prefillSeq" in body
    assert "!prefilling" in code[code.index("function updateCopy()"):code.index("async function onCopy()")]


def test_review_answers_are_sent_and_forgotten_for_next_patient():
    code = report_js()
    assert "answers, reviews }" in code[code.index("async function prefillAndCompose()"):code.index("function showNotes(")]
    assert "delete reviews[id]" in code[code.index("function forgetAnswers()"):code.index("function isNextReport(")]


def test_review_can_be_answered_again_after_failure_and_is_cleared_with_the_form():
    code = report_js()
    body = code[code.index("async function prefillAndCompose()"):code.index("function showNotes(")]
    assert "restoreReview()" in body
    clear = code[code.index('el("clear").addEventListener'):code.index('el("goto-lung")')]
    assert "forgetReviews()" in clear
    revise = code[code.index('el("mode-revise").addEventListener'):code.index('el("clear").addEventListener')]
    assert "showReview([])" in revise


def test_manual_ticks_forgotten_for_next_patient():
    """複製後或全部清除後，手動勾選不沿用到下一位病人。"""
    code = report_js()
    assert "markFormCopied()" in code[code.index("async function onCopy()"):code.index("function showApp(")]
    assert 'el("copy").addEventListener("click", markFormCopied)' in code
    assert "of copiedGroups) manualGroups.delete" in code[code.index("async function generate("):code.index("async function poll(")]
    assert "forgetManual()" in code[code.index("function clearAll()"):code.index("async function init()")]
