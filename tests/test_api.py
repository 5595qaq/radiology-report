"""#8 最小前端用的 API：勾選表選項、產生、解析原勾選表、修訂分期。

不保存輸入與輸出（spec「資料儲存」）；錯誤回應不回填輸入內容（spec「Log」）。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.lung_form import OPTIONS, generate, LungForm
from app.main import app

client = TestClient(app)
ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data" / "samples" / "lung_form"
TITLE = "Imaging Report Form for the Lung Cancer 肺癌"

FORM = {"imaging_date": "2026/09/30", "modality": ["CT"], "location": ["RLL"], "size": "measurable",
        "size_cm": "5.1", "t": ["T4_nodule"], "n": ["N2b"], "m": ["M1c1"]}


# ---------- 選項 ----------

def test_options_follow_template_order_and_wording():
    options = client.get("/api/lung-form/options").json()
    assert [(o["field"], o["value"]) for o in options] == [(f, v) for f, v, _ in OPTIONS]
    template = (ROOT / "data" / "templates" / "lung_form.txt").read_text(encoding="utf-8")
    collapsed = " ".join(template.split())          # 換行接續的選項合成一行顯示
    for option, (_, _, prefix) in zip(options, OPTIONS):
        assert option["label"].startswith(prefix)
        assert "□" + option["label"] in collapsed    # 畫面上的文字就是模板原文
    labels = {o["value"]: o["label"] for o in options}
    assert labels["CT"] == "CT scan"
    assert labels["Other"] == "Other: ____"
    assert labels["T4_invasion"].endswith("or brachial plexus")   # 換行接續的文字也要


def test_options_carry_group_headings():
    """T1:、T2:、T3:、T4: 與 M1: 是模板中沒有方框的標題，畫面分組用。"""
    options = {o["value"]: o for o in client.get("/api/lung-form/options").json()}
    assert options["T3_size"]["group"] == "T3:"
    assert options["T4_nodule"]["group"] == "T4:"
    assert options["T1b"]["group"] == "T1:"
    assert options["M1a"]["group"] == "M1: Distant metastasis"
    assert options["Tx"]["group"] is None


# ---------- 產生 ----------

def test_generate_returns_form_text_with_crlf():
    body = client.post("/api/lung-form", json=FORM).json()
    expected = generate(LungForm(**FORM)).text
    assert body["text"] == expected
    assert "\r\n" in body["text"]
    assert body["errors"] == [] and body["warnings"] == []
    assert body["chars"] == len(expected.replace("\r\n", "\n"))
    assert body["max_chars"] == 4000


def test_generate_reports_staging_errors():
    body = client.post("/api/lung-form", json={**FORM, "m": ["M1c"]}).json()
    assert body["text"] is None
    assert body["errors"] == ["M1c 需細分為 M1c1 或 M1c2"]
    assert body["chars"] == 0


def test_generate_suggests_t_by_size():
    body = client.post("/api/lung-form", json={**FORM, "size_cm": "3.5", "t": ["T1c"]}).json()
    assert body["warnings"] == ["T 類別與大小不符"]
    assert body["suggested_t"] == "T2a"
    assert client.post("/api/lung-form", json={**FORM, "size": None, "size_cm": None}).json()["suggested_t"] is None


@pytest.mark.parametrize("data, message", [
    ({**FORM, "imaging_date": "2026-09-30"}, "日期格式應為 YYYY/MM/DD"),
    ({**FORM, "size_cm": "５.１"}, "大小只填數字（單位 cm），例如 5.1"),
    ({**FORM, "size_cm": None}, "勾選 Measurable 時要填大小"),
    ({**FORM, "t": ["SENTINEL_1234"]}, "T 的選項無法辨識"),
    ({**FORM, "unknown": 1}, "有無法辨識的欄位"),
    ({k: v for k, v in FORM.items() if k != "imaging_date"}, "請填檢查日期"),
])
def test_invalid_input_gives_readable_error(data, message):
    response = client.post("/api/lung-form", json=data)
    assert response.status_code == 422
    assert response.json()["errors"] == [message]


def test_validation_error_does_not_echo_input():
    data = {**FORM, "imaging_date": "SENTINEL_1234", "t": ["SENTINEL_5678"]}
    response = client.post("/api/lung-form", json=data)
    assert response.status_code == 422
    assert "SENTINEL" not in response.text


def test_malformed_json_does_not_echo_input():
    response = client.post("/api/lung-form", content=b'{"imaging_date": "SENTINEL_1234"',
                           headers={"content-type": "application/json"})
    assert response.status_code == 422
    assert "SENTINEL" not in response.text


def test_responses_are_not_cached():
    """草稿含病人資料，不讓瀏覽器或中間設備快取。"""
    assert client.post("/api/lung-form", json=FORM).headers["cache-control"] == "no-store"


# ---------- 解析原勾選表 ----------

def test_parse_returns_form_for_ui():
    text = (SAMPLES / "example_with_free_text.txt").read_text(encoding="utf-8")
    body = client.post("/api/lung-form/parse", json={"text": text}).json()
    assert body["errors"] == []
    form = body["form"]
    assert form["imaging_date"] == "2026/09/30"
    assert form["location"] == ["RLL"] and form["m"] == ["M1c"]
    assert form["size"] == "measurable" and form["size_cm"] == "5.1"


def test_parse_errors():
    body = client.post("/api/lung-form/parse", json={"text": "FINDINGS: SENTINEL_1234"}).json()
    assert body == {"form": None, "errors": ["找不到勾選表"]}


def test_parse_rejects_huge_input():
    response = client.post("/api/lung-form/parse", json={"text": "x" * 100_001})
    assert response.status_code == 422
    assert response.json()["errors"] == ["貼上的內容太長"]


# ---------- 修訂分期 ----------

def test_revise():
    sample = (SAMPLES / "example_revised_staging.txt").read_text(encoding="utf-8")
    original = sample[sample.index(TITLE + "\n"):]
    revised = {"imaging_date": "2026/09/29", "modality": ["CT"], "location": ["LUL"], "size": "measurable",
               "size_cm": "7.5", "t": ["T4_size"], "n": ["N2a"], "m": ["M0"]}
    body = client.post("/api/lung-form/revise",
                       json={"original_text": original, "revised": revised, "conf_date": "2026/11/12"}).json()
    assert body["errors"] == []
    assert body["text"].startswith(TITLE + " ( revised staging after 11/12 chest conf meeting)\r\n")
    assert body["warnings"] == ["修訂分期全文（含前面的報告文字）超過 4000 字"]
    assert body["suggested_t"] == "T4"


def test_revise_errors():
    body = client.post("/api/lung-form/revise", json={
        "original_text": "nothing", "revised": FORM, "conf_date": "11/12"}).json()
    assert body["text"] is None
    assert body["errors"] == ["討論會日期格式應為 YYYY/MM/DD", "原勾選表：找不到勾選表"]


# ---------- code review 補充 ----------

@pytest.mark.parametrize("date", ["2026/13/01", "2026/02/30"])
def test_impossible_date_gives_fixed_message(date):
    response = client.post("/api/lung-form", json={**FORM, "imaging_date": date})
    assert response.json()["errors"] == ["日期不存在"]
    assert date not in response.text


def test_unexpected_value_error_message_not_passed_through(monkeypatch):
    """只放行程式自訂的固定訊息；其他例外訊息可能含輸入值。"""
    from app import api
    assert api._message({"type": "value_error", "loc": ("body", "imaging_date"),
                         "msg": "Value error, time data 'SENTINEL_1234' does not match"}) == "檢查日期 的值無法辨識"


def test_revised_form_validation_errors_are_labelled():
    revised = {k: v for k, v in FORM.items() if k != "imaging_date"}
    body = client.post("/api/lung-form/revise", json={
        "original_text": "x", "revised": revised, "conf_date": "2026/11/12"}).json()
    assert body["errors"] == ["修訂版：請填檢查日期"]


def test_revise_chars_include_report_text_before_form():
    sample = (SAMPLES / "example_revised_staging.txt").read_text(encoding="utf-8")
    original = "FINDINGS: " + "x" * 100 + "\n\n" + sample[sample.index(TITLE + "\n"):]
    revised = {"imaging_date": "2026/09/29", "modality": ["CT"], "location": ["LUL"], "size": "measurable",
               "size_cm": "7.5", "t": ["T4_size"], "n": ["N2a"], "m": ["M0"]}
    body = client.post("/api/lung-form/revise",
                       json={"original_text": original, "revised": revised, "conf_date": "2026/11/12"}).json()
    assert body["chars"] == len(body["text"].replace("\r\n", "\n")) + len("FINDINGS: " + "x" * 100 + "\n\n")


def test_static_files_not_cached():
    """更新後瀏覽器要重新確認 app.js、style.css，不能用舊程式配新 API。"""
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"


def test_revised_model_level_errors_are_labelled():
    revised = {**FORM, "size_cm": None}
    body = client.post("/api/lung-form/revise", json={
        "original_text": "x", "revised": revised, "conf_date": "2026/11/12"}).json()
    assert body["errors"] == ["修訂版：勾選 Measurable 時要填大小"]


def test_missing_revised_form_message():
    body = client.post("/api/lung-form/revise", json={"original_text": "x", "conf_date": "2026/11/12"}).json()
    assert body["errors"] == ["請填修訂版勾選"]


def test_lung_form_text_fields_via_api():
    body = client.post("/api/lung-form", json={
        "imaging_date": "2026/09/30", "modality": ["CT"], "location": ["Other"], "size": "measurable",
        "size_cm": "5.1", "t": ["T3_size"], "n": ["N0"], "m": ["M0"], "protocol": "thin section",
        "location_other": "hilum", "other_findings": "Old TB."}).json()
    assert body["errors"] == []
    assert "Imaging Protocol: thin section " in body["text"] and "■Other: hilum " in body["text"]
    assert "6. Other findings:\r\n  Old TB.\r\n" in body["text"]


def test_lung_form_text_field_errors_are_fixed_messages():
    r = client.post("/api/lung-form", json={"imaging_date": "2026/09/30", "location_other": "SENTINEL_1234"})
    assert r.status_code == 422
    assert r.json()["errors"] == ["有填 Other 部位時要勾選 Location 的 Other"]
    r = client.post("/api/lung-form", json={"imaging_date": "2026/09/30", "protocol": "SENTINEL_1234\n"})
    assert r.json()["errors"] == ["Imaging Protocol 不可換行"]
