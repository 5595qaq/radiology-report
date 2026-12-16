"""F5 總分期：AJCC／IASLC 第 9 版（docs/spec.md「總分期」）。

只用規則，不交給 LLM。資訊不足時回傳錯誤原因，不猜（CLAUDE.md 規則 6）。
錯誤訊息給醫師看，只寫類別，不含病人資料。
"""

from __future__ import annotations

from dataclasses import dataclass

T_VALUES = {"Tis", "T0", "TX", "T1", "T1mi", "T1a", "T1b", "T1c", "T2", "T2a", "T2b", "T3", "T4"}
N_VALUES = {"NX", "N0", "N1", "N2", "N2a", "N2b", "N3"}
M_VALUES = {"M0", "M1", "M1a", "M1b", "M1c", "M1c1", "M1c2"}

M1_STAGE = {"M1a": "IVA", "M1b": "IVA", "M1c1": "IVB", "M1c2": "IVB"}

N_COLUMNS = ("N0", "N1", "N2a", "N2b", "N3")
_ROWS = {
    #       N0     N1     N2a    N2b     N3
    "T1mi": ("IA1", "IIA", "IIB", "IIIA", "IIIB"),
    "T1a":  ("IA1", "IIA", "IIB", "IIIA", "IIIB"),
    "T1b":  ("IA2", "IIA", "IIB", "IIIA", "IIIB"),
    "T1c":  ("IA3", "IIA", "IIB", "IIIA", "IIIB"),
    "T2a":  ("IB", "IIB", "IIIA", "IIIB", "IIIB"),
    "T2b":  ("IIA", "IIB", "IIIA", "IIIB", "IIIB"),
    "T3":   ("IIB", "IIIA", "IIIA", "IIIB", "IIIC"),
    "T4":   ("IIIA", "IIIA", "IIIB", "IIIB", "IIIC"),
}
# M0 時的分期表：M0_TABLE[(T, N)]
M0_TABLE = {(t, n): s for t, row in _ROWS.items() for n, s in zip(N_COLUMNS, row)}

OCCULT = "Occult carcinoma"
# stage() 可能回傳的所有總分期
STAGE_GROUPS = frozenset(M0_TABLE.values()) | frozenset(M1_STAGE.values()) | {"0", OCCULT}

# 需細分的類別
SUBDIVIDE = {
    "T1": "T1 需細分為 T1mi、T1a、T1b 或 T1c",
    "T2": "T2 需細分為 T2a 或 T2b",
    "N2": "N2 需細分為 N2a 或 N2b",
    "M1": "M1 需細分為 M1a、M1b 或 M1c",
    "M1c": "M1c 需細分為 M1c1 或 M1c2",
}


def unchecked(label: str) -> str:
    """「T 未勾選」等訊息；勾選表的 IMP 也用來辨認同一則錯誤。"""
    return f"{label} 未勾選"


# 不分大小寫：勾選表模板印 Tx、NX，CSV 寫 TX，關鍵字可能是小寫
_CANONICAL = {v.lower(): v for v in T_VALUES | N_VALUES | M_VALUES}


@dataclass(frozen=True)
class StageResult:
    """成功時 stage 有值、errors 為空；失敗時 stage 為 None、errors 列出所有原因。"""
    stage: str | None
    errors: tuple[str, ...]

    def __post_init__(self):
        if (self.stage is None) == (not self.errors):
            raise ValueError("StageResult 必須恰有 stage 或 errors 其中之一")

    @property
    def ok(self) -> bool:
        return not self.errors


def _normalize(value, allowed: set[str]) -> str | None:
    """回傳標準寫法；空白回傳 ""；無法辨識回傳 None。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return ""
    canonical = _CANONICAL.get(value.lower())
    return canonical if canonical in allowed else None


def _t_errors(t: str, n: str) -> list[str]:
    if not t:
        return [unchecked("T")]
    if t == "TX":
        # TX 只在 N0 時有分期（Occult carcinoma）；N 未勾選時先補 N
        return [] if n in ("", "N0") else ["T 無法評估"]
    if t == "T0":
        return ["無原發腫瘤證據"]
    if t == "Tis":
        return [] if n in ("", "N0", "NX") else ["Tis 只能搭配 N0、M0"]
    if t in SUBDIVIDE:
        return [SUBDIVIDE[t]]
    return []


def _n_errors(n: str) -> list[str]:
    if not n:
        return [unchecked("N")]
    if n == "NX":
        return ["N 無法評估"]
    if n in SUBDIVIDE:
        return [SUBDIVIDE[n]]
    return []


def stage(t, n, m) -> StageResult:
    """輸入 T、N、M 字串，回傳總分期，或一次列出所有錯誤原因。

    錯誤訊息不回填輸入內容：輸入欄位可能誤含報告文字，而錯誤訊息可能被記錄。
    """
    values = {}
    unknown = []
    for label, value, allowed in (("T", t, T_VALUES), ("N", n, N_VALUES), ("M", m, M_VALUES)):
        values[label] = _normalize(value, allowed)
        if values[label] is None:
            unknown.append(f"{label} 的值無法辨識")
    if unknown:  # 打錯的值一律回報，即使有 M1
        return StageResult(stage=None, errors=tuple(unknown))
    t, n, m = values["T"], values["N"], values["M"]

    if m in M1_STAGE:
        return StageResult(stage=M1_STAGE[m], errors=())  # 有 M1 時不看 T、N
    if m in SUBDIVIDE:
        return StageResult(stage=None, errors=(SUBDIVIDE[m],))  # M1 未細分：一定是 IV 期，T、N 不影響

    errors = ([] if m else [unchecked("M")]) + _t_errors(t, n) + _n_errors(n)
    if errors:
        return StageResult(stage=None, errors=tuple(errors))

    # 以下 M0，且 T、N 都已完整
    if t == "TX":
        return StageResult(stage=OCCULT, errors=())
    if t == "Tis":
        return StageResult(stage="0", errors=())
    return StageResult(stage=M0_TABLE[(t, n)], errors=())
