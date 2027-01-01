"""F6 一致性、F7 拼字與日期格式、F8 字數：產生或貼入報告後檢查，有出入就提醒（只用規則，不交給 LLM）。

輸入整份報告文字（自由文字，後面可接肺癌勾選表）。只提醒、不改寫。
訊息只寫類別與行號，不回填報告內容（spec「Log」）；拼字提醒的字取自 config/checks.yaml。

F6 一致性（spec「一致性檢查」1–9）：
 1 Impression 的肺葉、大小、日期都要在 Findings（含標頭）出現；Findings 沒寫日期時不比對日期
 2 Impression 的左右側要在 Findings 出現
 3 Findings 段落標題寫了肺葉或左右側時，內容不可出現其他肺葉或另一側
 4 同一病灶前後描述一致：同一肺葉在 Findings 與 Impression 的判讀類別不同（例如 suspicious meta 與
   indeterminate）；或同一肺葉在 Findings 中既描述為 clear／unremarkable 又有異常；
   或格式的正常句寫沒有（No lymphadenopathy、No pleural effusion…），報告別處卻描述了這類異常
 5 勾選表 Location 與 Impression 第一項（最重要的病灶）的肺葉一致；勾了的肺葉要在 Findings 出現
 6 勾了 N1–N3 時，自由文字要有淋巴結描述
 7 M1c 要細分為 M1c1／M1c2（N2 也要細分為 N2a／N2b，規則 6）
 8 IMP 的 T／N／M 與勾選一致
 9 肺葉縮寫有效（config/checks.yaml 的 lobes）
判讀類別與詞表在本檔，待醫師確認。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

import yaml

from app.anatomy import allowed_sides, find_lobes, find_sides, invalid_lobe_abbreviations, side_of
from app.checks import MAX_CHARS, char_count
from app.keywords import CHECKS_PATH
from app.loose import UNCONFIRMED
from app.lung_form import TEMPLATE_LINES, form_tnm
from app.revision import parse_form

MISSPELLINGS: dict[str, str] = yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["misspellings"]
_MISSPELLING = re.compile(r"\b(" + "|".join(map(re.escape, MISSPELLINGS)) + r")\b", re.IGNORECASE)
_FORM_TITLE = TEMPLATE_LINES[0]

Kind = Literal["consistency", "form", "spelling", "date", "length"]


@dataclass(frozen=True)
class Issue:
    kind: Kind
    message: str
    line: int | None = None     # 從 1 起算；整份報告層級的提醒為 None
    item: int | None = None     # F6 的檢查項 1–9


# ---------- 切段 ----------

_FINDINGS = re.compile(r"\s*findings\s*:\s*$", re.IGNORECASE)
_IMPRESSION = re.compile(r"\s*(?:impression|imp)\s*:\s*(.*)$", re.IGNORECASE)
_RECOMMEND = re.compile(r"\s*recommendations?\s*:", re.IGNORECASE)
# 段落標題：「1.Lungs:」「Right upper  Lobe :」「LUL: There is ...」；標題最多 6 個字
_HEADING = re.compile(r"\s*(?:[0-9]+\s*[.,]\s*)?([A-Za-z][A-Za-z ,&/.\-]*?)\s*:\s*(.*)$")


@dataclass
class _Report:
    lines: list[str]                 # 自由文字（勾選表之前）
    findings: list[int]              # Findings 與標頭（Impression 之前）的行索引
    findings_body: list[int]         # Findings: 之後、Impression 之前
    impression: list[int]            # Impression 到 Recommendation 之前
    recommendation: list[int]        # Recommendation 之後
    form_start: int | None


def _split(text: str) -> _Report:
    lines = re.split(r"\r\n|\r|\n", text)
    # 標題前有空白或是修訂版標題也算勾選表開始：交給 parse_form 回報無法解析，不把勾選表當成自由文字
    form_start = next((i for i, line in enumerate(lines) if line.strip().startswith(_FORM_TITLE)), None)
    free = lines[:form_start] if form_start is not None else lines
    # 先找 Findings 之後的 Impression：Clinical Information 可能貼了含 IMP: 的舊報告
    body = next((i for i, line in enumerate(free) if _FINDINGS.match(line)), 0)
    imps = [i for i, line in enumerate(free) if _IMPRESSION.match(line)]
    imp = next((i for i in imps if i > body), imps[0] if imps else len(free))
    start = next((i + 1 for i, line in enumerate(free[:imp]) if _FINDINGS.match(line)), 0)
    end = next((i for i in range(imp + 1, len(free)) if _RECOMMEND.match(free[i])), len(free))
    return _Report(lines=free, findings=list(range(imp)), findings_body=list(range(start, imp)),
                   impression=list(range(imp, end)) if imp < len(free) else [],
                   recommendation=list(range(end, len(free))) if imp < len(free) else [], form_start=form_start)


def _text(report: _Report, rows: list[int]) -> str:
    return "\n".join(report.lines[i] for i in rows)


# ---------- 大小、日期 ----------

_NUM = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_SIZE = re.compile(rf"(?<![0-9.])({_NUM}(?:\s*[x×*]\s*{_NUM})*)\s*(mm|cm)\b", re.IGNORECASE)
# 西元年開頭的日期寫法：2023/12/18、2023/6/29、2023.12./14、2023/03
_DATE = re.compile(r"(?<![0-9])([12][0-9]{3})\s*([./\-])\s*([0-9]{1,2})(?:\s*[./\-]+\s*([0-9]{1,2}))?(?![0-9])\.?")


def _sizes(text: str) -> set[str]:
    """大小一律換算成 mm 比對（1.5 cm 與 15 mm 相同）。"""
    out = set()
    for m in _SIZE.finditer(text):
        scale = Decimal(10) if m.group(2).lower() == "cm" else Decimal(1)
        for n in re.findall(_NUM, m.group(1)):
            try:
                out.add(format((Decimal(n) * scale).normalize(), "f"))
            except InvalidOperation:
                out.add(n)
    return out


def _dates(text: str) -> set[str]:
    out = set()
    for m in _DATE.finditer(text):
        y, mo, d = m.group(1), m.group(3), m.group(4)
        out.add(f"{y}/{int(mo):02d}/{int(d):02d}" if d else f"{y}/{int(mo):02d}")
    return out


# ---------- 判讀類別（檢查項 4） ----------

_SENTENCE_SPLIT = re.compile(r"(?<=[.;])\s+|(?<=\.)(?=[A-Z])")
_CERTAINTY = [  # (類別, pattern)；同一句可屬多類
    ("malignant", re.compile(r"\b(?:meta\b|metasta\w*|malignan\w*|carcinoma\w*|cancer\w*|tumou?r\w*|neoplas\w*)", re.IGNORECASE)),
    ("indeterminate", re.compile(r"\bindeterminate\b", re.IGNORECASE)),
    ("benign", re.compile(r"\b(?:benign\w*|inflammat\w*|inflammatoy)", re.IGNORECASE)),
]
_RULE_OUT = re.compile(r"\bR/O\b|\brule\s+out\b|\bdifferential\b", re.IGNORECASE)   # 列出鑑別診斷，不算判讀
_NORMAL = re.compile(r"\b(?:appears?|are|is)\s+(?:clear|normal|unremarkable)\b", re.IGNORECASE)
# 否定的子句（no evidence of malignancy、there is no nodule in RUL）：從否定詞到逗號、分號或句點
_NEGATED = re.compile(r"\b(?:no|not|without|negative\s+for)\b[^,;.]*", re.IGNORECASE)


def _affirmed(text: str) -> str:
    return _NEGATED.sub(" ", text)


def _certainty(text: str) -> set[str]:
    if _RULE_OUT.search(text):
        return set()
    text = _affirmed(text)
    return {name for name, p in _CERTAINTY if p.search(text)}


def _sentences(report: _Report, rows: list[int]) -> list[tuple[int, str]]:
    out = []
    for i in rows:
        out += [(i, s) for s in _SENTENCE_SPLIT.split(report.lines[i]) if s.strip()]
    return out


# ---------- F6 ----------

_LYMPH = re.compile(r"\blymph\w*|\badenopath\w*|\bL\.?\s?Ns?\b|\bnodes?\b", re.IGNORECASE)
_TNM = re.compile(r"T[0-9A-Za-z]+N[0-9A-Za-z]+M[0-9A-Za-z]+")


def _sides_in(text: str) -> set[str]:
    """明寫的左右側，加上提到的肺葉所在的那一側。"""
    return find_sides(text) | {side_of(lobe) for lobe in find_lobes(text)}


def _first_line(report: _Report, rows: list[int], pred) -> int | None:
    return next((i + 1 for i in rows if pred(report.lines[i])), None)


def _check_impression(report: _Report) -> list[Issue]:
    if not report.impression:
        return []
    issues = []
    find_text, imp_rows = _text(report, report.findings), report.impression
    f_lobes, f_sizes, f_dates = find_lobes(find_text), _sizes(find_text), _dates(find_text)
    f_sides = allowed_sides(find_sides(find_text), f_lobes)

    def flag(message: str, item: int, bad) -> None:
        line = _first_line(report, imp_rows, bad)
        issues.append(Issue("consistency", message, line, item))

    if any(find_lobes(report.lines[i]) - f_lobes for i in imp_rows):
        flag("Impression 的肺葉與 Findings 不一致", 1, lambda t: find_lobes(t) - f_lobes)
    if any(_sizes(report.lines[i]) - f_sizes for i in imp_rows):
        flag("Impression 的大小與 Findings 不一致", 1, lambda t: _sizes(t) - f_sizes)
    if f_dates and any(_dates(report.lines[i]) - f_dates for i in imp_rows):
        flag("Impression 的日期與 Findings 不一致", 1, lambda t: _dates(t) - f_dates)
    if any(_sides_in(report.lines[i]) - f_sides for i in imp_rows):
        flag("Impression 的左右側與 Findings 不一致", 2, lambda t: _sides_in(t) - f_sides)
    return issues


# 標題只由肺葉名稱組成（RUL/RML/RLL 寫成全名有 9 個字）時不受 6 個字的限制
_LOBE_WORDS = re.compile(r"\b(?:right|left|upper|middle|lower|lobes?|lingula|and)\b|[\s,/&.\-]", re.IGNORECASE)


def _check_headings(report: _Report) -> list[Issue]:
    issues = []
    lobes: set[str] = set()
    sides: set[str] = set()
    for i in report.findings_body:
        line = report.lines[i]
        if not line.strip():        # 空行結束一個段落，標題不再套用到後面
            lobes, sides = set(), set()
            continue
        m = _HEADING.match(line)
        content = line
        if m and (len(m.group(1).split()) <= 6 or not _LOBE_WORDS.sub("", m.group(1))):
            title, content = m.group(1), m.group(2)
            lobes = find_lobes(title)
            sides = allowed_sides(find_sides(title), lobes) if (lobes or find_sides(title)) else set()
        if not content.strip() or not (lobes or sides):
            continue
        bad_lobe = bool(lobes) and bool(find_lobes(content) - lobes)
        if bad_lobe or (sides and _sides_in(content) - sides):
            issues.append(Issue("consistency", "段落標題的肺葉或左右側與內容不一致", i + 1, 3))
    return issues


def _check_same_lesion(report: _Report) -> list[Issue]:
    issues = []
    findings = _sentences(report, report.findings_body or report.findings)
    # Findings 與 Impression 對同一肺葉的判讀類別不同
    for i, s in _sentences(report, report.impression):
        lobes, cert = find_lobes(s), _certainty(s)
        if not lobes or not cert:
            continue
        for _, f in findings:
            f_cert = _certainty(f)
            if find_lobes(f) & lobes and f_cert and f_cert.isdisjoint(cert):
                issues.append(Issue("consistency", "同一病灶在 Findings 與 Impression 的判讀不同", i + 1, 4))
                break
    # Findings 中同一肺葉既描述為正常又有異常
    normal = {lb: i for i, s in findings if _NORMAL.search(s) for lb in find_lobes(s)}
    abnormal = {lb for _, s in findings if not _NORMAL.search(s) for lb in find_lobes(_affirmed(s))}
    for lobe in sorted(normal.keys() & abnormal):
        issues.append(Issue("consistency", "同一肺葉在 Findings 中既描述為正常又有異常", normal[lobe] + 1, 4))
    return issues


# 正常句與異常描述矛盾：異常常寫在 other: 的 Others 段，格式 A–D 的正常句照樣印出；統一格式則是醫師自己寫的正常描述
# (標籤, 異常的寫法, 正常句裡被否定的詞, 正常句的其他寫法)
_I = re.IGNORECASE
_LN = r"(?:lymph\s*nodes?|L\.?\s?Ns?\b)"
_SIZE_WORD = r"[0-9.]+\s*(?:mm|cm)\b"
_BONE = r"(?:ribs?|vertebra\w*|spine|spinal|sternum|sternal|scapul\w*|clavic\w*|bones?)"
_MASS = r"(?:mass(?:es)?|tumou?rs?|lesions?|cysts?|nodules?|neoplasms?|lipomas?|teratomas?|h(?:a)?ematomas?)"
# 縱隔與腫塊之間可以夾的字（大小、形容詞、動詞）；換到其他部位或只是移位時不算
_GAP = (r"(?:(?!(?:shift\w*|displac\w*|deviat\w*|abut\w*|adjacent|near|lymph|lungs?|lobes?|pleura\w*|RUL|RML|RLL|LUL|LLL)\b)"
        r"[\w./,-]+\s+)")
_IN_LUNG = r"\b(?:lungs?|pulmonary|lobes?|RUL|RML|RLL|LUL|LLL|lingul\w*)\b"
_ELSEWHERE = r"\b(?:suspicious|other|additional|further|satellite|new|left|right|lobes?|RUL|RML|RLL|LUL|LLL|lingul\w*)\b"
_ORGANS = [
    ("淋巴結",
     re.compile(rf"\blymphadenopath\w*|\badenopath\w*|\bLAPs?\b|\b(?:enlarg\w*|prominent|bulky|necrotic)\s+(?:[\w-]+\s+){{0,3}}{_LN}"
                rf"|\b{_LN}\s+(?:[\w-]+\s+){{0,2}}(?:enlarge\w*|prominent|bulky|necrotic|metasta\w*)"
                rf"|\b{_LN}[\s,]*(?:size\s*|measuring\s*)?{_SIZE_WORD}", _I),
     re.compile(rf"\blymphadenopath\w*|\badenopath\w*|\bLAPs?\b|\b{_LN}", _I),
     re.compile(rf"\b{_LN}\s+(?:(?:is|are)\s+)?not\s+(?:significantly\s+)?enlarged\b", _I)),
    ("肋膜積水", re.compile(r"\bpleural\s+effusions?", _I),
     re.compile(r"(?<!pericardial )\beffusions?|\bpleural\s+(?:or|and)\s+pericardial\s+effusions?", _I), None),
    ("氣胸", re.compile(r"\bpneumothora\w*|\bPTX\b", _I), re.compile(r"\bpneumothora\w*|\bPTX\b", _I), None),
    ("心包膜積液", re.compile(r"\bpericardial\s+effusions?", _I),
     re.compile(r"\bpericardial\s+(?:(?:or|and)\s+pleural\s+)?effusions?", _I),
     None),
    ("心臟變大", re.compile(r"\bcardiomegaly\b|\benlarged\s+heart\b|\bheart\s+is\s+enlarged\b", _I),
     re.compile(r"\bcardiomegaly\b|\benlarged\s+heart\b|\b(?:heart|cardiac)\s+enlargement\b", _I),
     re.compile(r"\b(?:heart(?:\s+size)?|cardiac\s+size)\s+(?:(?:is|appears)\s+)?(?:normal|unremarkable|within\s+normal|not\s+enlarged)"
                r"|\bnormal\s+(?:heart|cardiac)\s+size\b", _I)),
    ("骨頭",
     re.compile(r"\bosteoblastic\b|\bosteolytic\b|\blytic\s+lesions?|\bsclerotic\s+(?:lesions?|changes?)"
                r"|\bfractures?\b|\b(?:bone|bony|osseous)\s+(?:meta\w*|lesions?)|\brib\s+(?:destruction|erosion)\w*"
                rf"|\b{_BONE}\s+(?:body\s+|bodies\s+)?(?:meta\w*|lesions?)"
                rf"|\b(?:meta|metasta\w*|lesions?)\s+(?:in|of|at|to|involving)\s+(?:(?!near\b|abutting\b|adjacent\b)[\w-]+\s+){{0,4}}?{_BONE}\b", _I),
     re.compile(r"\b(?:osseous|bones?|bony)\b|\bfractures?\b", _I),
     re.compile(r"\b(?:bones?|bony\s+(?:thorax|structures?)|osseous\s+structures?)\s+(?:(?:is|are)\s+)?(?:intact|normal|unremarkable)\b", _I)),
    # 以下配合統一格式（config/formats/U.yaml）的正常句
    ("肺部", re.compile(r"^(?=.*\b(?:lungs?|pulmonary|lobes?|RUL|RML|RLL|LUL|LLL|lingul\w*)\b).*\b(?:nodul\w*|mass(?:es)?|consolidation\w*|opacit\w*"
                      r"|infiltrat\w*|ggos?|emphysema\w*|fibrosis|cavit\w*|metasta\w*)\b", _I),
     re.compile(r"\bsuspicious\s+pulmonary\s+nodule", _I),
     re.compile(r"^\s*(?:the\s+)?(?:both\s+)?lungs?(?:\s+fields?)?\s+(?:(?:is|are)\s+)?clear\b", _I)),
    # 醫師自己寫的 No lung nodule、No consolidation；寫了 other 或指定位置的不算和別處矛盾
    ("肺結節或腫塊", re.compile(rf"^(?=.*{_IN_LUNG}).*\b(?:nodul\w*|mass(?:es)?)\b", _I),
     re.compile(rf"^(?!.*{_ELSEWHERE})(?:.*\b(?:pulmonary|lung)\s+(?:nodul\w*|mass(?:es)?)|no\s+(?:nodules?|mass(?:es)?)(?:\s+(?:or|and)\s+\w+)?\s*\.?\s*$)", _I), None),
    ("肺實變", re.compile(rf"^(?=.*{_IN_LUNG}).*\bconsolidat\w*", _I),
     re.compile(rf"^(?!.*{_ELSEWHERE}).*\bconsolidat\w*", _I), None),
    ("肋膜增厚或結節", re.compile(r"\bpleural(?:[\s-]+based)?\s+(?:thickening|nodul\w*|plaques?|mass(?:es)?|lesions?)|\bthickened\s+pleura"
                               r"|\bpleura\s+is\s+thickened|\b(?:thickening|nodul\w*|plaques?|mass(?:es)?)\s+(?:of|in|on|along)\s+"
                               r"(?:(?:the|right|left|both|bilateral|parietal|visceral)\s+)*pleura\b", _I),
     re.compile(r"\bpleural\b.*\b(?:thickening|nodularity)", _I), None),
    ("氣道", re.compile(r"\bendobronchial\b|\bendotracheal\s+(?:lesion|mass|nodule)\w*"
                      r"|\b(?:trachea\w*|bronch(?:us|i|ial))\s+(?:[\w-]+\s+){0,2}(?:stenosis|narrow\w*|obstruct\w*|occlu\w*)"
                      r"|\b(?:stenosis|narrow\w*|obstruct\w*|occlu\w*)\s+(?:[\w-]+\s+){0,5}?(?:trachea|bronch(?:us|i))\b", _I),
     re.compile(r"(?!)"), re.compile(r"\b(?:trachea|airways?)\b.*\bpatent\b", _I)),
    ("血管", re.compile(r"\batheroscl\w*|\baneurysm\w*|\bdissection\b|\bembol\w*|\bthromb\w*|\bfilling\s+defects?\b"
                      r"|\b(?:coronary|aort\w*|vascular)\b.*\b(?:calcifi\w*|plaques?|plaues|dilat\w*|ectasia|stenosis)", _I),
     re.compile(r"(?!)"), re.compile(r"^\s*unremarkable\.?\s*$", _I)),   # 單獨一行：格式 D 的 Vessels
    ("縱隔腫塊", re.compile(rf"\bmediastinal\s+{_GAP}{{0,4}}{_MASS}\b"
                          rf"|\b{_MASS}\s+{_GAP}{{0,8}}(?:in|of|within|from|at)\s+(?:the\s+)?(?:[\w-]+\s+){{0,3}}mediastinum\b"
                          rf"|\bthymic\s+{_GAP}{{0,3}}(?:{_MASS}|carcinomas?)\b|\bthymomas?\b", _I),
     re.compile(r"\bmediastinal\s+mass", _I), None),
    ("縱隔侵犯", re.compile(rf"\b(?:inva(?:d|s)\w*|infiltrat\w*|encas\w*|extend\w*\s+(?:in)?to)\s+{_GAP}{{0,4}}mediastinum\b"
                          r"|\bmediastinal\s+(?:invasion|infiltration|extension)\b", _I),
     re.compile(r"\bmediastinal\s+mass", _I), None),
    ("主動脈瘤", re.compile(r"^(?!(?=.*\babdominal\b)(?!.*\b(?:thoracic|ascending|arch|descending|root)\b))(?=.*\baort\w*).*\b(?:aneurysm\w*|dilat\w*|ectasia)", _I),
     re.compile(r"\baortic\s+aneurysm", _I), None),
    ("肝臟或腎上腺", re.compile(r"^(?=.*\b(?:liver|hepatic|adrenals?)\b).*\b(?:nodul\w*|mass(?:es)?|lesions?|cysts?|tumou?rs?"
                            r"|metasta\w*|adenomas?|hemangiomas?)\b|\bhepatoma\b", _I),
     re.compile(r"\bfocal\s+lesion\b.*\b(?:liver|adrenal)", _I), None),
    *((label, re.compile(rf"^(?=.*\b{organ}\b).*\b(?:nodul\w*|mass(?:es)?|lesions?|cysts?|tumou?rs?|metasta\w*|adenomas?|hemangiomas?)\b", _I),
       re.compile(rf"\b{organ}\s+(?:nodul\w*|mass(?:es)?|lesions?|metasta\w*)", _I),
       re.compile(rf"\b{organ}(?:\s+glands?)?\s+(?:(?:is|are)\s+)?(?:normal|unremarkable)\b", _I))
      for label, organ in (("肝臟", "(?:liver|hepatic)"), ("腎上腺", "adrenals?"))),
    ("胸壁", re.compile(r"\bchest\s+wall\s+(?:invasion|mass\w*|lesion\w*|tumou?r\w*)|\brib\s+(?:destruction|erosion|fracture)\w*", _I),
     re.compile(r"\bchest\s+wall\s+(?:invasion|mass)|\brib\s+destruction", _I), None),
    # 只算「和之前比較」的寫法；increased markings、decreased volume 這類描述不算
    ("新的或有變化",
     re.compile(rf"\bnew(?:ly)?\b|\bprogress(?:ion|ed)\b|\b(?:increas|decreas)\w*\s+(?:in\s+)?size\b"
                rf"|\binterval\s+(?:increase|decrease|growth|enlargement|progression)\w*"
                rf"|\b(?:partial|complete)\s+response\b|\bresponse\s+(?:to|after|comparing)\b"
                rf"|\bregress(?:ion|ed)\b|\bshr[iu]nk\w*|\bresol(?:ved|ution)\b"
                rf"|\b(?:prev(?:ious(?:ly)?)?|was|from)\s+{_SIZE_WORD}", _I),
     re.compile(r"\bnew\s+abnormalit\w*|\binterval\s+changes?", _I), None),
]
# 否定的範圍：從否定詞到句末，遇到 but／however／分號為止；「no change of X」只否定 change，X 不算被否定
_NEGATION = re.compile(r"\b(?:no|not|without|negative\s+for|absence\s+of)\b"
                       r"(?:(?!\b(?:but|however)\b)[^;])*?(?:\bchanges?\b|(?=\b(?:but|however)\b)|(?=;)|$)", _I)
# 句點後有空白，或小寫字母／數字的句點後直接接大寫開頭的字（pneumothorax.Small）；L.Ns 不拆
_PLAIN_SENTENCE = re.compile(r"(?<=[.;])\s+|(?<=[a-z0-9)]\.)(?=[A-Z][a-z])")


# 已切除的腫塊不算現有的異常（thymectomy for thymoma、resected thymoma）；逗號後面另外描述的照算
_REMOVED = re.compile(r"\b(?:thymectomy|resection|resected|excision|excised|removal|removed|history)\b"
                      r"(?:\s+(?!with\b|and\b|but\b)[\w-]+){0,4}?\s+(?:mediastinal\s+(?:mass|tumou?r|cyst|lesion)\w*|thymoma\w*|teratoma\w*)", _I)


def _plain_sentences(report: _Report, rows: list[int]) -> list[tuple[int, str]]:
    return [(i, s) for i in rows for s in _PLAIN_SENTENCE.split(report.lines[i]) if s.strip()]


def _check_normal_vs_abnormal(report: _Report) -> list[Issue]:
    findings = _plain_sentences(report, report.findings_body or report.findings)
    described = findings + _plain_sentences(report, report.impression)
    issues = []
    for label, abnormal, negated, normal in _ORGANS:
        def is_abnormal(s: str) -> bool:
            # R/O 之後是鑑別診斷，不算描述；前面已寫出的異常照算（mediastinal mass, R/O thymoma）
            described_part = _REMOVED.sub(" ", s[:m.start()] if (m := _RULE_OUT.search(s)) else s)
            return (not (normal and normal.search(s))
                    and bool(abnormal.search(_NEGATION.sub(" ", described_part))))

        # 正常句：否定了這類異常、而且同一句沒有肯定的同類描述（without pathologic fracture 不算正常句）
        normal_line = next((i for i, s in findings if not is_abnormal(s) and (
            any(negated.search(m.group()) for m in _NEGATION.finditer(s)) or (normal and normal.search(s)))), None)
        if normal_line is not None and any(is_abnormal(s) for _, s in described):
            issues.append(Issue("consistency", f"報告描述了{label}的異常，但這行正常句寫沒有，請確認是否刪改這句",
                                normal_line + 1, 4))
    return issues


def _describes_nodes(report: _Report) -> bool:
    """有描述淋巴結：只有標題（Lymph Nodes:）或被否定的句子（No enlarged … lymph nodes）不算。"""
    for _, s in _plain_sentences(report, list(range(len(report.lines)))):
        heading = _HEADING.match(s)
        if not (heading and not heading.group(2).strip()) and _LYMPH.search(_NEGATION.sub(" ", s)):
            return True
    return False


def _as_location(lobes: set[str]) -> set[str]:
    return {"LUL" if lobe == "Lingula" else lobe for lobe in lobes}


def _check_lobe_abbreviations(report: _Report) -> list[Issue]:
    return [Issue("consistency", "肺葉縮寫無效", i + 1, 9)
            for i, line in enumerate(report.lines) if invalid_lobe_abbreviations(line)]


def _check_form(text: str, report: _Report) -> list[Issue]:
    parsed = parse_form(text)
    if parsed.form is None:
        line = report.form_start + 1 if report.form_start is not None else None
        return [Issue("form", f"勾選表無法解析，未檢查第 5–8 項（{e}）", line) for e in parsed.errors]
    form, issues = parsed.form, []
    line = report.form_start + 1
    free = "\n".join(report.lines)

    # 5 Location 與 Impression 第一項（勾選表沒有 lingula 選項，lingula 屬左上葉）
    location = {v for v in form.location if v != "Other"}
    first = None
    if report.impression:
        first = _IMPRESSION.match(report.lines[report.impression[0]]).group(1).strip() or None
    if first is None:
        first = next((report.lines[i] for i in report.impression[1:] if report.lines[i].strip()
                      and not re.fullmatch(r"\s*[0-9]+\.\s*", report.lines[i])), None)
    first_lobes = _as_location(find_lobes(first)) if first else set()
    f_lobes = _as_location(find_lobes(_text(report, report.findings)))
    missing = first_lobes - location if "Other" not in form.location else set()
    if missing or location - f_lobes:
        issues.append(Issue("consistency", "勾選表 Location 與 Findings／Impression 的肺葉不一致", line, 5))

    # 6 N 分期要有淋巴結描述
    if form.n & {"N1", "N2", "N2a", "N2b", "N3"} and not _describes_nodes(report):
        issues.append(Issue("consistency", "勾選了 N 分期，但報告沒有淋巴結描述（或只寫沒有腫大）", line, 6))

    # 4 勾了 T4 侵犯縱隔（這一項也包含其他構造），報告卻寫 No mediastinal mass
    if "T4_invasion" in form.t:
        i = next((i for i, s in _plain_sentences(report, report.findings_body)
                  if any(re.search(r"\bmediastinal\s+mass", m.group(), _I) for m in _NEGATION.finditer(s))), None)
        if i is not None:
            issues.append(Issue("consistency", "勾選表 T4 勾了侵犯縱隔等構造，但這行寫沒有縱隔腫塊，請確認這句", i + 1, 4))

    # 7 M1c、N2 要細分
    if "M1c" in form.m and not form.m & {"M1c1", "M1c2"}:
        issues.append(Issue("consistency", "M1c 尚未細分為 M1c1／M1c2", line, 7))
    if "N2" in form.n and not form.n & {"N2a", "N2b"}:
        issues.append(Issue("consistency", "N2 尚未細分為 N2a／N2b", line, 7))

    # 8 IMP 的 T／N／M 與勾選一致
    tnm = form_tnm(form)
    m = _TNM.search(" ".join(parsed.imp.splitlines())) if parsed.imp else None
    if not tnm.errors and (m is None or m.group().upper() != "".join(tnm.parts).upper()):
        issues.append(Issue("consistency", "IMP 的 T／N／M 與勾選不一致", line, 8))
    return issues


# ---------- F7 ----------

def _check_unconfirmed(report: _Report) -> list[Issue]:
    return [Issue("consistency", "這一行還有「有或沒有」待確認的標記，請改成確定的寫法", i + 1)
            for i, line in enumerate(report.lines) if f"[{UNCONFIRMED}" in line]


def _check_spelling(report: _Report) -> list[Issue]:
    issues = []
    for i, line in enumerate(report.lines):
        for m in _MISSPELLING.finditer(line):
            wrong = m.group(1).lower()
            issues.append(Issue("spelling", f"拼字：{wrong} → {MISSPELLINGS[wrong]}", i + 1))
    return issues


# 建議、追蹤的日期本來就在未來，不提醒「晚於今天」
_PLANNED = re.compile(r"\b(?:follow\w*|f/u|re-?check\w*|schedul\w*|next|plan\w*|suggest\w*|recommend\w*|due)\b",
                      re.IGNORECASE)


def _check_dates(report: _Report, today: date) -> list[Issue]:
    issues = []
    planned_rows = set(report.recommendation)
    for i, line in enumerate(report.lines):
        for m in _DATE.finditer(line):
            y, sep, mo, d = m.group(1), m.group(2), m.group(3), m.group(4)
            if d is None:
                issues.append(Issue("date", "日期只有年月，請補上日（YYYY/MM/DD）", i + 1))
                continue
            try:
                value = date(int(y), int(mo), int(d))
            except ValueError:
                issues.append(Issue("date", "日期不存在", i + 1))
                continue
            # 比較日期、檢查日期不會在未來（醫師輸入模擬測試：CMP 打成明年）；Recommendation 與追蹤句除外
            if value > today and i not in planned_rows and not _PLANNED.search(line):
                issues.append(Issue("date", "日期晚於今天，請確認年份", i + 1))
            if not re.fullmatch(r"[0-9]{4}/[0-9]{2}/[0-9]{2}", m.group().rstrip(".")):
                issues.append(Issue("date", "日期格式應統一為 YYYY/MM/DD（年月日）", i + 1))
    return issues


# ---------- 對外 ----------

def check_report(text: str, today: date | None = None) -> list[Issue]:
    report = _split(text)
    issues: list[Issue] = []
    issues += _check_impression(report)
    issues += _check_headings(report)
    issues += _check_same_lesion(report)
    issues += _check_normal_vs_abnormal(report)
    if report.form_start is not None:
        issues += _check_form(text, report)
    issues += _check_lobe_abbreviations(report)
    issues += _check_unconfirmed(report)
    issues += _check_spelling(report)
    issues += _check_dates(report, today or date.today())
    if char_count(text) > MAX_CHARS:
        issues.append(Issue("length", f"報告超過 {MAX_CHARS} 字"))
    return issues
