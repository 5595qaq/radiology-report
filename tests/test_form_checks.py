"""#6 依大小建議 T 類別、勾選檢查。

spec「總分期」：依大小建議 T 類別時（T1a ≤1、T1b >1–2、T1c >2–3、T2a >3–4、T2b >4–5、T3 >5–7、T4 >7 cm），
與勾選不符只提醒，不自動改。提醒訊息不含大小等病人資料（spec「Log」）。
"""

import pytest

from app.lung_form import T0_WARNING, LungForm, generate, t_by_size

SIZE_MISMATCH = "T 類別與大小不符"


def form(size_cm=None, **kw) -> LungForm:
    if size_cm is not None:
        kw.update(size="measurable", size_cm=size_cm)
    return LungForm(imaging_date="2026/09/30", n={"N0"}, m={"M0"}, **kw)


# ---------- 依大小建議 T 類別 ----------

@pytest.mark.parametrize("size_cm, t", [
    ("0.5", "T1a"), ("1", "T1a"), ("1.0", "T1a"),
    ("1.01", "T1b"), ("2", "T1b"),
    ("2.1", "T1c"), ("3", "T1c"), ("3.00", "T1c"),
    ("3.1", "T2a"), ("4", "T2a"),
    ("4.5", "T2b"), ("5", "T2b"),
    ("5.1", "T3"), ("7", "T3"),
    ("7.01", "T4"), ("12", "T4"),
])
def test_t_by_size(size_cm, t):
    assert t_by_size(size_cm) == t


# ---------- 大小與勾選相符：不提醒 ----------

@pytest.mark.parametrize("size_cm, t", [
    ("0.8", {"T1a"}),
    ("1.5", {"T1b"}),
    ("2.5", {"T1c"}),
    ("2.5", {"T1mi"}),
    ("3.5", {"T2a"}),
    ("4.5", {"T2b"}),
    ("6.7", {"T3_size"}),              # example_revised_staging.txt 原版
    ("7.5", {"T4_size"}),              # example_revised_staging.txt 修訂版
    ("5.1", {"T4_nodule"}),            # example_with_free_text.txt：5.1 cm 為 T3，另勾 T4 條件 → T4
    ("5.1", {"T3_size", "T4_nodule"}),
    ("2", {"T2a"}),                    # T2a 也可因侵犯臟層肋膜等，小於 3 cm 仍可能是 T2a
    ("2", {"T2b"}),                    # T2b：with similar features as T2a
    ("2", {"T3_invasion"}),
    ("1.5", {"T4_invasion"}),
])
def test_consistent_size_no_warning(size_cm, t):
    result = generate(form(size_cm, t=t))
    assert result.errors == ()
    assert result.warnings == ()


# ---------- 大小與勾選不符：只提醒，照樣產生勾選表 ----------

@pytest.mark.parametrize("size_cm, t", [
    ("3.5", {"T1c"}),                  # 大小已是 T2a，勾的最高類別較低
    ("5.1", {"T2b"}),
    ("7.5", {"T3_size"}),
    ("7.5", {"T3_invasion"}),
    ("8", {"T2a", "T3_nodule"}),       # 取最高者 T3 仍低於大小的 T4
    ("1.5", {"T1c"}),                  # 只依大小的選項，大小不在其範圍內
    ("2.5", {"T1b"}),
    ("0.8", {"T1b"}),
    ("6", {"T4_size"}),
    ("4", {"T3_size"}),
    ("3.5", {"T1mi"}),                 # T1mi 限 <=3 cm
    ("6", {"T3_size", "T4_size"}),     # 6 cm 不是 >7 cm；勾了的格子會印成 ■，每一格都要符合
    ("3.5", {"T1c", "T2a"}),
    # T1a 也可為限於支氣管壁的任何大小，但仍提醒醫師確認，避免大腫瘤誤勾 T1a
    ("4", {"T1a"}),
    ("12", {"T1a"}),
])
def test_size_mismatch_warns_but_still_generates(size_cm, t):
    result = generate(form(size_cm, t=t))
    assert result.errors == ()
    assert result.text is not None
    assert result.warnings == (SIZE_MISMATCH,)


def test_size_mismatch_does_not_change_checked_t():
    """只提醒，不自動改：IMP 仍是醫師勾的 T。"""
    result = generate(form("3.5", t={"T1c"}))
    assert "staging T1cN0M0, stage IA3 " in result.text
    assert "■T1c:" in result.text and "□T2a:" in result.text


@pytest.mark.parametrize("kw", [
    dict(t={"T1c"}),                                         # 沒填大小
    dict(t={"T1c"}, size="non_measurable"),
    dict(size_cm="3.5", t={"Tx"}),                           # TX、T0、Tis 不依大小比對
    dict(size_cm="3.5", t={"T0"}),
    dict(size_cm="3.5", t={"Tis"}),
    dict(size_cm="3.5", t={"Tx", "T1c"}),                   # T 勾選本身已是錯誤，先修正 T
])
def test_no_size_comparison(kw):
    # T0＋M0 另有「無法分期」的提醒（見 test_imp.py），這裡只看沒有大小不符
    assert SIZE_MISMATCH not in generate(form(**kw)).warnings
    assert all(w == T0_WARNING for w in generate(form(**kw)).warnings)


def test_warning_has_no_patient_data():
    result = generate(form("3.27", t={"T1c"}))
    assert result.warnings == (SIZE_MISMATCH,)
    assert all("3.27" not in w and "cm" not in w for w in result.warnings)


def test_warnings_also_given_when_form_has_errors():
    """醫師補勾 N 之前就先看到大小不符，一次修正。"""
    result = generate(LungForm(imaging_date="2026/09/30", size="measurable", size_cm="3.5",
                               t={"T1c"}, m={"M0"}))
    assert result.text is None
    assert result.errors == ("N 未勾選",)
    assert result.warnings == (SIZE_MISMATCH,)


# ---------- 勾選檢查：M1c 未細分、互斥選項 ----------

@pytest.mark.parametrize("kw, error", [
    (dict(t={"T1a"}, n={"N0"}, m={"M1c"}), "M1c 需細分為 M1c1 或 M1c2"),
    (dict(t={"T1a"}, n={"N2"}, m={"M0"}), "N2 需細分為 N2a 或 N2b"),
    (dict(t={"Tx", "T1a"}, n={"N0"}, m={"M0"}), "T 勾選了多個類別，請只保留一個"),
    (dict(t={"T1a"}, n={"NX", "N1"}, m={"M0"}), "N 勾選了多個類別，請只保留一個"),
    (dict(t={"T1a"}, n={"N0"}, m={"M0", "M1b"}), "M 勾選了多個類別，請只保留一個"),
])
def test_unsubdivided_and_exclusive_choices_are_reported(kw, error):
    """這些在 #5 已是錯誤（不產生勾選表），比提醒更嚴格；這裡確認都有回報。"""
    result = generate(LungForm(imaging_date="2026/09/30", **kw))
    assert result.text is None
    assert error in result.errors
