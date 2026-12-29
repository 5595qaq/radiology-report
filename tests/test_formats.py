"""#9（tasks 第 8 項）F1 格式與正常段落：未輸入的段落與設定檔正常句逐字相同。"""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.formats import FORMATS, ReportInput, render
from app.main import app

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "formats"
client = TestClient(app)


def _yaml(fmt: str) -> dict:
    return yaml.safe_load((CONFIG / f"{fmt}.yaml").read_text(encoding="utf-8"))


def _normals(fmt: str) -> list[tuple[str, str]]:
    cfg = _yaml(fmt)
    findings = cfg["findings"]
    sections = findings["sections"] if isinstance(findings, dict) and "sections" in findings else findings
    if isinstance(sections, dict):
        return []
    return [(s["title"], s["normal"]) for s in sections if s.get("normal")]


def ok(**kwargs) -> str:
    result = render(ReportInput(**kwargs))
    assert result.errors == (), result.errors
    return result.text


# ---------- 設定檔載入 ----------

def test_all_formats_load():
    assert sorted(FORMATS) == ["A", "B", "C", "D", "E", "U"]
    for fmt in FORMATS:
        assert FORMATS[fmt].name == _yaml(fmt)["name"]


# ---------- 正常句逐字 ----------

@pytest.mark.parametrize("fmt", ["A", "B", "C", "D"])
def test_empty_sections_use_normal_sentences_verbatim(fmt):
    fields = {"clinical_info": "abnormal GGO over chest CT",
              "months": "3", "primary_cancer_short": "colon cancer"}
    used = {k: v for k, v in fields.items() if k in FORMATS[fmt].placeholders}
    paragraphs = [{"title": "Right Upper Lobe", "text": "x"}] if fmt in "AC" else []
    sections = {"lungs": "a dense nodule in RML size 3.5mm"} if fmt == "D" else {}
    text = ok(format=fmt, fields=used, paragraphs=paragraphs, sections=sections, impression=["x"])
    lines = text.split("\r\n")
    for title, normal in _normals(fmt):
        assert normal in lines, (title, normal)
        heading = lines[lines.index(normal) - 1]
        assert heading.endswith(f"{title}:")


def test_output_is_crlf_only():
    text = ok(format="A", paragraphs=[{"title": "Right Upper Lobe", "text": "a\nb\r\nc"}], impression=["x"],
              fields={"months": "3"})
    assert "\n" not in text.replace("\r\n", "")
    assert "\r" not in text.replace("\r\n", "")
    assert "a\r\nb\r\nc" in text


def test_format_a_layout():
    text = ok(format="A", fields={"cmp_date": "2023/12/18", "stable_items": "focal interlobular thickening",
                                  "months": "3"},
              paragraphs=[{"title": "Right Upper Lobe", "text": "There is focal thickening."}],
              impression=["First.", "Second."])
    assert text == "\r\n".join([
        "Clinical Information:",
        "",
        "",
        "Technique:",
        "Non-contrast axial images of the chest were obtained.",
        "",
        "Findings:",
        "",
        "Right Upper Lobe:",
        "There is focal thickening.",
        "",
        "Comparison:",
        "Comparing with the previous study from 2023/12/18, the focal interlobular thickening appear stable. "
        "No new abnormalities or significant interval changes are observed.",
        "",
        "Other Lung Fields:",
        "No additional nodules, masses, or significant parenchymal changes are noted in the remaining lung fields.",
        "",
        "Pleura and Chest Wall:",
        "No pleural effusions or pneumothoraces. The chest wall appears intact without masses or deformities.",
        "",
        "Mediastinum and Hila:",
        "No mediastinal or hilar lymphadenopathy. The heart and great vessels are unremarkable.",
        "",
        "Impression:",
        "1. First.",
        "2. Second.",
        "",
        "Recommendation:",
        "Continue clinical follow-up. Another imaging study may be warranted in 3 months.",
    ])


def test_entered_section_replaces_normal_sentence():
    text = ok(format="A", sections={"other_lung_fields": "A part solid nodule in LLL."},
              paragraphs=[{"title": "Right Upper Lobe", "text": "x"}], impression=["x"], fields={"months": "3"})
    assert "Other Lung Fields:\r\nA part solid nodule in LLL." in text
    assert _yaml("A")["findings"][2]["normal"] not in text


def test_blank_section_counts_as_not_entered():
    text = ok(format="B", fields={"clinical_info": "colon ca"}, sections={"heart": "  \n "}, impression=["x"])
    assert _yaml("B")["findings"][2]["normal"] in text


def test_comparison_omitted_without_its_fields():
    text = ok(format="A", paragraphs=[{"title": "Right Upper Lobe", "text": "x"}], impression=["x"],
              fields={"months": "3"})
    assert "Comparison:" not in text


def test_comparison_with_partial_fields_is_error():
    result = render(ReportInput(format="A", fields={"cmp_date": "2023/12/18", "months": "3"}, impression=["x"],
                                paragraphs=[{"title": "Right Upper Lobe", "text": "x"}]))
    assert result.text is None
    assert any("stable_items" in e for e in result.errors)


def test_recommendation_override_and_omission():
    text = ok(format="A", recommendation="Biopsy check.", impression=["x"],
              paragraphs=[{"title": "Right Upper Lobe", "text": "x"}])
    assert text.endswith("Recommendation:\r\nBiopsy check.")
    text = ok(format="A", impression=["x"], paragraphs=[{"title": "Right Upper Lobe", "text": "x"}])
    assert "Recommendation" not in text


def test_recommendation_rejected_for_format_without_one():
    result = render(ReportInput(format="C", recommendation="x", impression=["x"],
                                paragraphs=[{"title": "Right Upper Lobe", "text": "x"}]))
    assert result.text is None and result.errors


# ---------- 各格式的特殊處理 ----------

def test_format_b_header_and_all_normal_impression():
    text = ok(format="B", fields={"clinical_info": "Adenocarcinoma of sigmoid colon s/p",
                                  "primary_cancer_short": "colon cancer"})
    assert text.startswith("Clinic information:\r\nAdenocarcinoma of sigmoid colon s/p\r\n\r\n"
                           "noncontrast CT of chest\r\n\r\nFindings:\r\n")
    assert ("Impression:\r\nNo evidence of pulmonary metastases in a patient with a history of colon cancer "
            "status post-surgical resection.") in text
    assert text.endswith("Recommendations:\r\nContinued routine oncological follow-up as indicated for colon cancer.")


CLINICAL_TITLES = {"A": "Clinical Information", "B": "Clinic information", "D": "CLINICAL INFORMATION"}


@pytest.mark.parametrize("fmt", ["A", "B", "D"])
@pytest.mark.parametrize("fields", [{}, {"clinical_info": " \n "}])
def test_blank_clinical_info_keeps_heading_and_reminds(fmt, fields):
    """選填：沒填時印標題、內容留一行空白，只提醒、不擋報告，也不帶入預設句。"""
    result = render(ReportInput(format=fmt, fields=fields, impression=["x"]))
    assert result.errors == ()
    lines = result.text.split("\r\n")
    assert lines[:3] == [f"{CLINICAL_TITLES[fmt]}:", "", ""] and lines[3]
    assert "\n" not in result.text.replace("\r\n", "")
    assert f"{CLINICAL_TITLES[fmt]} 尚未填寫" in result.warnings
    assert "Follow-up for post-operative changes" not in result.text


@pytest.mark.parametrize("fmt", ["A", "B", "D"])
def test_clinical_info_printed_as_entered(fmt):
    result = render(ReportInput(format=fmt, fields={"clinical_info": "LUL adenocarcinoma\npost VATS"}, impression=["x"]))
    assert result.text.startswith(f"{CLINICAL_TITLES[fmt]}:\r\nLUL adenocarcinoma\r\npost VATS\r\n\r\n")
    assert not any("尚未填寫" in w for w in result.warnings)


def test_missing_required_header_field_is_error(tmp_path, monkeypatch):
    """沒標 optional 的標頭，缺欄位仍是錯誤。"""
    from app.formats import _load
    path = tmp_path / "E.yaml"
    path.write_text('id: E\nname: e\nheader:\n  - title: T\n    default: "{needed}"\nfindings:\n  free: true\n',
                    encoding="utf-8")
    monkeypatch.setitem(FORMATS, "E", _load(path))
    result = render(ReportInput(format="E", impression=["x"]))
    assert result.text is None
    assert any("needed" in e for e in result.errors)


def test_format_d_numbered_sections_and_uppercase_headings():
    text = ok(format="D", fields={"clinical_info": "abnormal GGO over chest CT"},
              sections={"lungs": "a dense nodule in RML size 3.5mm"}, impression=["a dense nodule"])
    assert "\r\nFINDINGS:\r\n\r\n1.Heart & Great Vessels:\r\n" in text
    assert "\r\n\r\n2.Lungs:\r\na dense nodule in RML size 3.5mm\r\n\r\n3.Pleural Spaces:\r\n" in text
    assert "4.Mediastinum:" in text and "5.Vessels:" in text
    assert "6.Bones & Soft Tissue:" in text
    assert "Others" not in text                     # 選填段落沒輸入就不印
    assert "\r\nIMPRESSION:\r\na dense nodule" in text


def test_format_d_optional_section_numbered_when_entered():
    text = ok(format="D", fields={"clinical_info": "x"}, sections={"lungs": "x", "others": "liver unremarkable."},
              impression=["x"])
    assert "7.Others:\r\nliver unremarkable." in text


def test_format_d_without_lungs_warns_and_keeps_heading():
    result = render(ReportInput(format="D", fields={"clinical_info": "x"}, impression=["x"]))
    assert result.text is not None
    assert "2.Lungs:\r\n\r\n3.Pleural Spaces:" in result.text
    assert any("Lungs" in w for w in result.warnings)


def test_format_e_uses_paragraphs_only():
    text = ok(format="E", paragraphs=[{"title": "Lungs", "text": "Multiple nodules."},
                                      {"title": "Cardiovascular", "text": "Plaques."}], impression=["a", "b"])
    assert text == "\r\n".join(["Procedure:", "Non-contrast CT of the Chest", "", "Findings:", "", "Lungs:",
                                "Multiple nodules.", "", "Cardiovascular:", "Plaques.", "", "Impression:",
                                "1. a", "2. b"])


def test_single_impression_is_not_numbered():
    text = ok(format="C", paragraphs=[{"title": "Right Upper Lobe", "text": "x"}], impression=["Stable GGO."])
    assert text.endswith("Impression:\r\nStable GGO.")


def test_missing_impression_warns():
    result = render(ReportInput(format="C", paragraphs=[{"title": "Right Upper Lobe", "text": "x"}]))
    assert result.text.endswith("Impression:")
    assert any("Impression" in w for w in result.warnings)


def test_missing_abnormal_paragraph_warns_for_a_c_e():
    for fmt in "CE":
        result = render(ReportInput(format=fmt, impression=["x"]))
        assert result.text is not None
        assert result.warnings


# ---------- Findings 順序：心 → 肺 → 縱隔 → 骨 → 其它（醫師 2026/12/22 回覆，初版） ----------

GROUP_ORDER = ["heart", "lung", "mediastinum", "bone", "other"]


@pytest.mark.parametrize("fmt", ["A", "B", "C", "D"])
def test_sections_follow_group_order(fmt):
    groups = [s.group for s in FORMATS[fmt].sections]
    assert all(g in GROUP_ORDER for g in groups)
    assert groups == sorted(groups, key=GROUP_ORDER.index)


def test_format_b_order():
    text = ok(format="B", fields={"clinical_info": "x", "primary_cancer_short": "y"})
    titles = ["Heart:", "Lungs and Pleura:", "Mediastinum:", "Bone Structures:"]
    positions = [text.index(f"\r\n{t}\r\n") for t in titles]
    assert positions == sorted(positions)


def test_format_c_other_paragraph_after_bones():
    text = ok(format="C", paragraphs=[
        {"title": "Others", "text": "Internal fixation plate in the left clavicle.", "group": "other"},
        {"title": "Right Upper Lobe", "text": "A GGO."},
    ], impression=["x"])
    assert text.index("Right Upper Lobe:") < text.index("Mediastinum ,Hila and Pleura:") \
        < text.index("Bones and Soft Tissues:") < text.index("Others:\r\nInternal fixation plate")


def test_format_a_other_paragraphs_after_mediastinum():
    text = ok(format="A", fields={"months": "3"}, paragraphs=[
        {"title": "Right Upper Lobe", "text": "x"},
        {"title": "Others", "text": "Plate.", "group": "other"},
    ], impression=["x"])
    assert text.index("Right Upper Lobe:") < text.index("Other Lung Fields:") \
        < text.index("Mediastinum and Hila:") < text.index("Others:\r\nPlate.")


def test_lung_paragraph_is_default_group():
    text = ok(format="C", paragraphs=[{"title": "Right Upper Lobe", "text": "x"}], impression=["x"])
    assert text.index("Right Upper Lobe:") < text.index("Mediastinum ,Hila and Pleura:")


@pytest.mark.parametrize("fmt", ["A", "C"])
def test_other_only_paragraph_still_warns_missing_lung(fmt):
    """A、C 是肺部病灶追蹤，只有 other: 沒有異常肺葉時仍要提醒。"""
    result = render(ReportInput(format=fmt, impression=["x"], fields={"months": "3"} if fmt == "A" else {},
                                paragraphs=[{"title": "Others", "text": "Plate.", "group": "other"}]))
    assert result.text is not None
    assert "異常段落尚未輸入" in result.warnings


def test_format_e_with_other_group_paragraph_does_not_warn():
    result = render(ReportInput(format="E", impression=["x"],
                                paragraphs=[{"title": "Others", "text": "Plate.", "group": "other"}]))
    assert "異常段落尚未輸入" not in result.warnings


def test_format_e_ignores_group_and_keeps_input_order():
    text = ok(format="E", paragraphs=[{"title": "Others", "text": "o", "group": "other"},
                                      {"title": "Lungs", "text": "l"}], impression=["x"])
    assert text.index("Others:") < text.index("Lungs:")


def _write_format(tmp_path, sections: str) -> Path:
    path = tmp_path / "Z.yaml"
    path.write_text("id: Z\nname: z\nfindings:\n" + sections + "impression:\n  numbered: true\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("sections", [
    # 沒標 group
    "  - key: a\n    title: A\n    normal: x\n",
    # 順序不對：縱隔在心之前
    "  - key: a\n    title: A\n    group: mediastinum\n    normal: x\n"
    "  - key: b\n    title: B\n    group: heart\n    normal: x\n",
    # 段落位置只能是 lung 或 other
    "  - key: a\n    dynamic: true\n    group: heart\n",
])
def test_bad_group_config_fails_to_load(tmp_path, sections):
    from app.formats import _load
    with pytest.raises(ValueError):
        _load(_write_format(tmp_path, sections))


# ---------- 輸入錯誤 ----------

def test_unknown_section_is_error():
    result = render(ReportInput(format="B", fields={"clinical_info": "x"}, sections={"lungs": "x"}))
    assert result.text is None and result.errors


def test_section_of_dynamic_key_is_error():
    result = render(ReportInput(format="A", sections={"abnormal_lobes": "x"}, impression=["x"]))
    assert result.text is None and result.errors


def test_paragraphs_rejected_for_fixed_formats():
    result = render(ReportInput(format="B", fields={"clinical_info": "x"},
                                paragraphs=[{"title": "Lungs", "text": "x"}]))
    assert result.text is None and result.errors


def test_unknown_field_is_error():
    result = render(ReportInput(format="C", fields={"months": "3"}, impression=["x"],
                                paragraphs=[{"title": "Right Upper Lobe", "text": "x"}]))
    assert result.text is None and result.errors


def test_cmp_date_must_be_yyyy_mm_dd():
    result = render(ReportInput(format="A", fields={"cmp_date": "2023/6/29", "stable_items": "x"}, impression=["x"],
                                paragraphs=[{"title": "Right Upper Lobe", "text": "x"}]))
    assert result.text is None
    assert any("YYYY/MM/DD" in e for e in result.errors)


def test_errors_do_not_echo_input():
    secret = "SENTINEL_1234"
    result = render(ReportInput(format="B", fields={secret: secret}, sections={secret: secret},
                                paragraphs=[{"title": secret, "text": secret}], recommendation=secret))
    assert result.errors
    assert not any(secret in e for e in result.errors)


def test_over_char_limit_warns():
    result = render(ReportInput(format="E", paragraphs=[{"title": "Lungs", "text": "x" * 4100}], impression=["x"]))
    assert result.text is not None
    assert any("4000" in w for w in result.warnings)


def test_paragraph_title_with_line_break_is_error():
    result = render(ReportInput(format="E", paragraphs=[{"title": "Right Upper\nLobe", "text": "x"}],
                                impression=["x"]))
    assert result.text is None and result.errors


def test_all_normal_impression_not_used_when_sections_entered():
    result = render(ReportInput(format="B", fields={"clinical_info": "colon ca", "primary_cancer_short": "colon cancer"},
                                sections={"lungs_pleura": "A 1.2 cm nodule in RUL."}))
    assert result.text is not None
    assert "No evidence of pulmonary metastases" not in result.text
    assert any("Impression" in w for w in result.warnings)


def test_input_size_limits():
    with pytest.raises(ValueError):
        ReportInput(format="E", impression=["x"] * 51)
    with pytest.raises(ValueError):
        ReportInput(format="E", paragraphs=[{"title": "Lungs", "text": "x" * 20_001}])


# ---------- API ----------

def test_api_report():
    body = {"format": "B", "fields": {"clinical_info": "colon ca", "primary_cancer_short": "colon cancer"}}
    response = client.post("/api/report", json=body)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["errors"] == []
    assert data["text"].startswith("Clinic information:\r\n")
    assert data["chars"] > 0 and data["max_chars"] == 4000


def test_api_report_too_long_without_echo():
    response = client.post("/api/report", json={"format": "E", "impression": ["SENTINEL_1234" * 2000]})
    assert response.status_code == 422
    assert "SENTINEL_1234" not in response.text


def test_api_report_rejects_unknown_format_without_echo():
    response = client.post("/api/report", json={"format": "SENTINEL_1234"})
    assert response.status_code == 422
    assert "SENTINEL_1234" not in response.text
