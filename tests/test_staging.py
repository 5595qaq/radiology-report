"""F5 總分期（AJCC／IASLC 第 9 版）。預期答案以 tests/staging_cases.csv 為準，不可修改答案。"""

import csv
from pathlib import Path

import pytest

from app.staging import StageResult, stage

CASES_FILE = Path(__file__).parent / "staging_cases.csv"


def load_cases():
    with open(CASES_FILE, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    return [pytest.param(r, id=f"{r['T']}-{r['N']}-{r['M'] or 'none'}") for r in rows]


@pytest.mark.parametrize("case", load_cases())
def test_staging_cases(case):
    result = stage(case["T"], case["N"], case["M"])
    if case["expected_stage"] == "ERROR":
        # note 欄就是給醫師看的錯誤原因
        assert result == StageResult(stage=None, errors=(case["note"],))
    else:
        assert result == StageResult(stage=case["expected_stage"], errors=())


def test_csv_covers_every_m0_combination():
    """spec 的 M0 分期表每一格都要有測試案例。"""
    with open(CASES_FILE, encoding="utf-8", newline="") as f:
        m0 = {(r["T"], r["N"]) for r in csv.DictReader(f) if r["M"] == "M0"}
    for t in ["T1mi", "T1a", "T1b", "T1c", "T2a", "T2b", "T3", "T4"]:
        for n in ["N0", "N1", "N2a", "N2b", "N3"]:
            assert (t, n) in m0, (t, n)


# ---------- CSV 之外的情況：資訊不足時回傳錯誤，不猜（CLAUDE.md 規則 6） ----------
# 以下預期答案由開發者依規則 6 訂定，待負責人確認。

def errors(t, n, m):
    result = stage(t, n, m)
    assert result.stage is None
    return result.errors


@pytest.mark.parametrize("t, n, m, expected", [
    ("T1", "N0", "M0", ("T1 需細分為 T1mi、T1a、T1b 或 T1c",)),
    ("T2", "N0", "M0", ("T2 需細分為 T2a 或 T2b",)),
    ("T2a", "N0", "M1", ("M1 需細分為 M1a、M1b 或 M1c",)),
    ("", "N0", "M0", ("T 未勾選",)),
    ("T2a", "", "M0", ("N 未勾選",)),
    ("T2a", "N0", None, ("M 未勾選",)),
    ("T0", "N1", "M0", ("無原發腫瘤證據",)),
    ("Tis", "N1", "M0", ("Tis 只能搭配 N0、M0",)),
    # Tis／TX 搭配 N 缺漏或 NX：先指出 N 的問題，不誤報成 T 的組合錯誤
    ("Tis", "", "M0", ("N 未勾選",)),
    ("Tis", "NX", "M0", ("N 無法評估",)),
    ("TX", "", "M0", ("N 未勾選",)),
    # 打錯的值：訊息不回填輸入內容（輸入可能誤含報告文字，錯誤訊息可能進 log）
    ("T5", "N0", "M0", ("T 的值無法辨識",)),
    ("T2a", "N4", "M0", ("N 的值無法辨識",)),
    ("T2a", "N0", "MX", ("M 的值無法辨識",)),
    ("T5", "N0", "M1a", ("T 的值無法辨識",)),  # 有 M1 也不接受打錯的值
    ("RUL 3.2 cm mass", "N0", "M0", ("T 的值無法辨識",)),
    (["T1a"], "N0", "M0", ("T 的值無法辨識",)),
    (5, "N0", "M0", ("T 的值無法辨識",)),
])
def test_incomplete_or_invalid_input_is_error(t, n, m, expected):
    assert errors(t, n, m) == expected


def test_all_problems_reported_at_once():
    """醫師一次看到所有要補的地方，不必一項一項來回修。"""
    assert errors("T1", "N2", "") == (
        "M 未勾選", "T1 需細分為 T1mi、T1a、T1b 或 T1c", "N2 需細分為 N2a 或 N2b")
    assert errors("TX", "NX", "M0") == ("T 無法評估", "N 無法評估")
    assert errors("T9", "N9", "M9") == ("T 的值無法辨識", "N 的值無法辨識", "M 的值無法辨識")


def test_m1_needing_subdivision_ignores_t_and_n():
    assert errors("T1", "N2", "M1c") == ("M1c 需細分為 M1c1 或 M1c2",)


def test_m1_ignores_unassessable_t_and_n():
    assert stage("T0", "N2", "M1b") == StageResult(stage="IVA", errors=())
    assert stage("Tis", "N3", "M1c2") == StageResult(stage="IVB", errors=())
    assert stage("", "", "M1a") == StageResult(stage="IVA", errors=())


@pytest.mark.parametrize("t, n, m, expected", [
    ("Tx", "N0", "M0", "Occult carcinoma"),  # 勾選表模板印的是 Tx
    ("t1a", "n0", "m0", "IA1"),
    ("TIS", "N0", "M0", "0"),
    ("T1MI", "N2B", "M0", "IIIA"),
    ("t4", "nx", "M1C1", "IVB"),
    (" T2a ", "N1 ", " M0", "IIB"),
])
def test_case_and_whitespace_ignored(t, n, m, expected):
    assert stage(t, n, m).stage == expected


def test_ok_property():
    assert stage("T1a", "N0", "M0").ok
    assert not stage("TX", "N1", "M0").ok


@pytest.mark.parametrize("stage_value, errs", [(None, ()), ("IA1", ("x",))])
def test_result_must_have_exactly_one_of_stage_or_errors(stage_value, errs):
    with pytest.raises(ValueError):
        StageResult(stage=stage_value, errors=errs)
