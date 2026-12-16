"""#5 IMP 與總分期：由勾選結果自動產生 IMP 行（含總分期），資訊不足時回傳錯誤。"""

import itertools
import re
from pathlib import Path

import pytest

from app.lung_form import OPTIONS, LungForm, form_tnm, generate
from app.lung_form import _render as render
from app.staging import stage

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data" / "samples" / "lung_form"
FORM_TITLE = "Imaging Report Form for the Lung Cancer"
IMP_PREFIX = "Lung cancer, preliminary imaging staging "


def crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def last_line(text: str) -> str:
    return text.rsplit("\r\n", 1)[1]


def form(**kw) -> LungForm:
    return LungForm(imaging_date="2026/09/30", **kw)


# example_with_free_text.txt 的勾選狀態（M1c 未細分，是範例中的錯誤）
SAMPLE = dict(imaging_date="2026/09/30", modality={"CT"}, location={"RLL"},
              size="measurable", size_cm="5.1", t={"T4_nodule"}, n={"N2b"}, m={"M1c"})


# ---------- 範例 ----------

def test_sample_with_unsubdivided_m1c_returns_error():
    result = generate(LungForm(**SAMPLE))
    assert result.text is None
    assert result.errors == ("M1c 需細分為 M1c1 或 M1c2",)


def test_sample_subdivided_gives_suggested_sentence():
    """spec 的建議句型：Lung cancer, preliminary imaging staging T4N2bM1c1, stage IVB (AJCC 9th edition)."""
    result = generate(LungForm(**{**SAMPLE, "m": {"M1c1"}}))
    assert result.errors == ()
    assert last_line(result.text) == \
        "Lung cancer, preliminary imaging staging T4N2bM1c1, stage IVB (AJCC 9th edition)."


def test_sample_subdivided_rest_matches_sample_verbatim():
    """除了 IMP 句子與 M1c1 的勾選，其餘與範例逐字相同。"""
    text = crlf((SAMPLES / "example_with_free_text.txt").read_text(encoding="utf-8"))
    expected = text[text.index(FORM_TITLE):]
    expected = expected.replace("■M1c: ", "□M1c: ").replace("□M1c1: ", "■M1c1: ")
    expected = expected.rsplit("\r\n", 1)[0]
    output = generate(LungForm(**{**SAMPLE, "m": {"M1c1"}})).text
    assert output.rsplit("\r\n", 1)[0] == expected


@pytest.mark.parametrize("kw, sentence", [
    # example_revised_staging.txt 修訂版：T4（>7 cm）、N2a、M0
    (dict(t={"T4_size"}, n={"N2a"}, m={"M0"}), "T4N2aM0, stage IIIB"),
    # example_revised_staging.txt 原版：T3（>5 cm）、N3、M1a（範例 IMP 為 T3N3M1a）
    (dict(t={"T3_size"}, n={"N3"}, m={"M1a"}), "T3N3M1a, stage IVA"),
])
def test_revised_staging_sample_forms(kw, sentence):
    result = generate(form(**kw))
    assert last_line(result.text) == f"{IMP_PREFIX}{sentence} (AJCC 9th edition)."


# ---------- 勾選 → T／N／M ----------

@pytest.mark.parametrize("kw, tnm", [
    (dict(t={"Tx"}, n={"N0"}, m={"M0"}), "TXN0M0"),          # 模板印 Tx，IMP 用 AJCC 寫法 TX
    (dict(t={"T1mi"}, n={"N1"}, m={"M0"}), "T1miN1M0"),
    (dict(t={"T3_size", "T3_invasion", "T3_nodule"}, n={"N0"}, m={"M0"}), "T3N0M0"),  # 同類別的多個描述
    (dict(t={"T4_invasion", "T4_nodule"}, n={"N0"}, m={"M0"}), "T4N0M0"),
    (dict(t={"T2a"}, n={"N2", "N2b"}, m={"M0"}), "T2aN2bM0"),    # 勾了 N2 與細項：以細項為準
    (dict(t={"T2a"}, n={"N1"}, m={"M1c", "M1c2"}), "T2aN1M1c2"),
    # spec「總分期」：T 分期取所有勾選條件中最高者（例如 5.1 cm 為 T3，另勾 T4 條件 → T4）
    (dict(t={"T3_size", "T4_nodule"}, n={"N0"}, m={"M0"}), "T4N0M0"),
    (dict(t={"T1a", "T2a"}, n={"N0"}, m={"M0"}), "T2aN0M0"),
    (dict(t={"T1mi", "T1c"}, n={"N0"}, m={"M0"}), "T1cN0M0"),
    (dict(t={"T2b", "T3_invasion", "T4_size"}, n={"N0"}, m={"M0"}), "T4N0M0"),
])
def test_form_tnm(kw, tnm):
    result = form_tnm(form(**kw))
    assert result.errors == ()
    assert result.tnm == tnm


# 句型待醫師確認（spec「待醫師確認」：IMP 加總分期的實際句型、Occult carcinoma 與 Tis 的寫法）；
# 醫師定案後依確認結果修改下列預期答案與 imp_staging()
@pytest.mark.parametrize("kw, sentence", [
    (dict(t={"Tx"}, n={"N0"}, m={"M0"}), "TXN0M0, occult carcinoma"),
    (dict(t={"Tis"}, n={"N0"}, m={"M0"}), "TisN0M0, stage 0"),
    (dict(t={"T1a"}, n={"N0"}, m={"M0"}), "T1aN0M0, stage IA1"),
    (dict(t={"T2b"}, n={"N2a"}, m={"M0"}), "T2bN2aM0, stage IIIA"),
    (dict(t={"T1c"}, n={"N3"}, m={"M1b"}), "T1cN3M1b, stage IVA"),
])
def test_imp_sentence(kw, sentence):
    result = generate(form(**kw))
    assert result.errors == ()
    assert last_line(result.text) == f"{IMP_PREFIX}{sentence} (AJCC 9th edition)."


# ---------- 資訊不足：回傳錯誤，不產生勾選表 ----------

@pytest.mark.parametrize("kw, errors", [
    (dict(t={"T2a"}, n={"N2"}, m={"M0"}), ("N2 需細分為 N2a 或 N2b",)),
    (dict(t={"T2a"}, n={"N1"}, m={"M1c"}), ("M1c 需細分為 M1c1 或 M1c2",)),
    (dict(t={"T2a"}, n={"N2"}, m={"M1c"}), ("N2 需細分為 N2a 或 N2b", "M1c 需細分為 M1c1 或 M1c2")),
    (dict(), ("T 未勾選", "N 未勾選", "M 未勾選")),
    (dict(n={"N0"}, m={"M1a"}), ("T 未勾選",)),               # M1 不看 T，但 IMP 要寫出 T
    (dict(t={"T1a"}, m={"M1b"}), ("N 未勾選",)),
    (dict(t={"T1a"}, n={"N0"}), ("M 未勾選",)),
    (dict(t={"T0"}, n={"N0"}, m={"M0"}), ("無原發腫瘤證據",)),
    (dict(t={"Tx"}, n={"N1"}, m={"M0"}), ("T 無法評估",)),
    (dict(t={"T1a"}, n={"NX"}, m={"M0"}), ("N 無法評估",)),
    (dict(t={"Tis"}, n={"N1"}, m={"M0"}), ("Tis 只能搭配 N0、M0",)),
    # TX、T0、Tis 與其他 T 互斥；N、M 勾了不同類別：不猜哪一個
    (dict(t={"Tx", "T2a"}, n={"N0"}, m={"M0"}), ("T 勾選了多個類別，請只保留一個",)),
    (dict(t={"T0", "Tis"}, n={"N0"}, m={"M0"}), ("T 勾選了多個類別，請只保留一個",)),
    (dict(t={"Tis", "T1a"}, n={"N0"}, m={"M0"}), ("T 勾選了多個類別，請只保留一個",)),
    (dict(t={"T1a"}, n={"N0", "N3"}, m={"M0"}), ("N 勾選了多個類別，請只保留一個",)),
    (dict(t={"T1a"}, n={"N2a", "N2b"}, m={"M0"}), ("N 勾選了多個類別，請只保留一個",)),
    (dict(t={"T1a"}, n={"N0"}, m={"M0", "M1a"}), ("M 勾選了多個類別，請只保留一個",)),
    (dict(t={"T1a"}, n={"N0"}, m={"M1c1", "M1c2"}), ("M 勾選了多個類別，請只保留一個",)),
    # M 未定時，只在 M0 才成立的 T／N 錯誤不報（醫師若要的是 M1，這些錯誤是假的）
    (dict(t={"T0"}, n={"N0"}, m={"M0", "M1a"}), ("M 勾選了多個類別，請只保留一個",)),
    (dict(t={"Tx"}, n={"NX"}), ("M 未勾選",)),
    (dict(t={"Tis"}, n={"N1"}), ("M 未勾選",)),
    (dict(t={"T1a"}, n={"N2"}), ("M 未勾選", "N2 需細分為 N2a 或 N2b")),   # 細分與 M 無關，照報
    (dict(t={"Tx", "T2a"}, n={"N0", "N1"}), (
        "T 勾選了多個類別，請只保留一個", "N 勾選了多個類別，請只保留一個", "M 未勾選")),
])
def test_errors(kw, errors):
    result = generate(form(**kw))
    assert result.text is None
    assert result.errors == errors


# ---------- 與 F5 分期一致 ----------

_T = [v for f, v, _ in OPTIONS if f == "t"]
_N = [v for f, v, _ in OPTIONS if f == "n"]
_M = [v for f, v, _ in OPTIONS if f == "m"]


@pytest.mark.parametrize("t, n, m", list(itertools.product(_T, _N, _M)))
def test_every_single_choice_agrees_with_stage(t, n, m):
    """每一種單選組合：IMP 的 T／N／M 與勾選一致，總分期與 stage() 相同。"""
    result = generate(form(t={t}, n={n}, m={m}))
    tnm = form_tnm(form(t={t}, n={n}, m={m}))
    expected = stage(*tnm.parts)
    if n == "N2":  # IMP 要印出 N，所以有 M1 時（stage() 不看 N）N2 也要細分
        assert result.text is None
        assert set(result.errors) == set(expected.errors) | {"N2 需細分為 N2a 或 N2b"}
        assert len(result.errors) == len(set(result.errors))
        return
    if not expected.ok:
        assert result.text is None
        assert result.errors == expected.errors
        return
    assert result.errors == ()
    match = re.fullmatch(re.escape(IMP_PREFIX) + r"(\S+), (?:stage (\S+)|occult carcinoma) \(AJCC 9th edition\)\.",
                         last_line(result.text))
    assert match and match.group(1) == tnm.tnm
    assert (match.group(2) or "Occult carcinoma") == expected.stage
    assert "\n" not in result.text.replace("\r\n", "")


# ---------- render 的輸入檢查 ----------

@pytest.mark.parametrize("stage_value", ["", "IV", "IVB\r\n", "stage IVB", "Occult"])
def test_render_rejects_unknown_stage(stage_value):
    with pytest.raises(ValueError):
        render(LungForm(**SAMPLE), tnm="T4N2bM1c1", stage=stage_value)


def test_errors_do_not_echo_input():
    result = generate(form(t={"Tis", "T2a"}, n={"N2"}, m={"M1c"}))
    for e in result.errors:
        assert "Tis" not in e and "T2a" not in e
