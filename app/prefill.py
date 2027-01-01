"""F9 由醫師輸入的發現預先勾選肺癌勾選表。只用規則，不交給 LLM；要不要附勾選表由醫師決定。

只看醫師寫的內容，不看報告自動印的正常句，也不看 LLM 寫的句子：沒寫淋巴結不等於 N0，沒寫轉移不等於 M0。
看不出來（跨兩葉、R/O、沒寫幾個轉移…）就留空並說明原因；留空時 generate() 不產生勾選表，
所以不會印出猜的分期。看不懂的發現逐項列出（unclear），醫師確認「與分期無關」的才略過。原發病灶與轉移的描述用允許清單：有認不得的字就不勾（不靠列舉所有侵犯或否定的寫法）。說明只用固定文字，不回填輸入內容（spec「Log」）。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from app.anatomy import find_lobes, find_sides, side_of
from app.keywords import Size
from app.loose import LUNGS, UNCONFIRMED, Interpretation, interpret
from app.lung_form import t_by_size

_I = re.IGNORECASE
_LESION = re.compile(r"\b(?:micro)?nodul\w*|\bmass(?:es)?\b|\btumou?rs?\b|\blesions?\b|\bGG[ON]s?\b|\bground[- ]glass\b", _I)
_CANCER = re.compile(r"\bcancers?\b|\w*carcinoma\b|\bmalignan\w*|\bprimary\b|\bbronchogenic\b", _I)
_PLURAL = re.compile(r"\bmultiple\b|\bseveral\b|\bnumerous\b|\bnodules\b|\bmasses\b|\blesions\b|\btumou?rs\b|\bGG[ON]s\b", _I)
# 只有直接形容病灶的才算良性（mass with calcification、mass + 另一顆 granuloma 不算）
_BENIGN = re.compile(r"(?<!non[- ])\b(?:calcified|benign|inflammatory)\s+(?:(?:small|tiny|multiple|lung|pulmonary)\s+)*"
                     r"(?:nodul\w*|mass(?:es)?|lesions?|tumou?rs?|GG[ON]s?)\b", _I)
_COUNT = re.compile(r"\b(?:micro)?nodul\w*|\bmass(?:es)?\b(?!-like)|\btumou?rs?\b|\blesions?\b|\bGG[ON]s?\b", _I)
_SUBSOLID = re.compile(r"\bGG[ON]s?\b|\bground[- ]glass\b|\b(?:part(?:ial(?:ly)?)?|semi|sub|non)[- ]?solid\b", _I)
_META = re.compile(r"\bmeta\b|\bmetasta\w*|\bmets\b|\bseeding\b|\bcarcinomatosis\b", _I)
_NEGATED = re.compile(r"\b(?:no|without|negative\s+for)\b[^,;.]*", _I)
# 出現在同一個發現就不當成確定的轉移：鑑別診斷、不確定、治療過或病史
_UNSURE = re.compile(r"(?<![\w/])(?:c/r/o|r/o|d/d|s/p)(?![\w/])|\brule\s+out\b|\bddx\b|\bdifferential\b|\bor\b|\bversus\b|\bvs\b|\?"
                     r"|\bindeterminate\b|\bpossib\w*|\bexclu\w*|\bequivocal\b|\bunlikely\b|\bnot\b|\bpost\b|\btreated\b"
                     r"|\bhistory\b|\bresolved\b|\bresect\w*", _I)
# 可能讓 T 高於依大小判定的描述
_INVASION = re.compile(r"\binva[ds]\w*|\babut\w*|\bencas\w*|\bextend\w*|\bextension\b|\bdestruct\w*|\berosion\b|\batelecta\w*"
                       r"|\bcollaps\w*|\bobstruct\w*|\bpneumonitis\b|\bmain\s+bronch\w*|\bendobronchial\b|\bcarina\b"
                       r"|\binfiltrat\w*|\bcross\w*|\bocclu\w*|\binvolve\w*|\blymphangi\w*"
                       r"|\bpleural\s+(?:retract\w*|tag\w*|indentation)|\bchest\s+wall\b", _I)
# 大小不能直接用：範圍、大於小於、距離或以前的大小
_SIZE_UNCLEAR = re.compile(r"[0-9]\s*(?:-|~|to)\s*[0-9.]+\s*(?:mm|cm)|[<>≤≥]|\b(?:from|was|previous\w*|prior|less|more|over|up\s+to)\b", _I)

_NODE = re.compile(r"\bnodes?\b|\blymphadenopath\w*|\badenopath\w*|\bL\.?\s?Ns?\b|\bLAPs?\b|\bnodal\b", _I)
_N1_SITE = re.compile(r"\bhil(?:ar|um)\b|\binterlobar\b|\bperibronchial\b|\bintrapulmonary\b", _I)
_SUBCARINAL = re.compile(r"\bsubcarinal\b", _I)
_N2_SITE = re.compile(r"\bmediastin\w*|\bparatracheal\b|\bprevascular\b|\bpara-?aortic\b|\bAP\s+window\b", _I)
_N3_SITE = re.compile(r"\bsupraclavicular\b|\bscalene\b", _I)
_FAR_NODE = re.compile(r"\baxilla\w*|\bcervical\b|\bneck\b|\babdom\w*|\bretroperiton\w*|\binguinal\b|\bcardiophrenic\b", _I)
_PLEURA = re.compile(r"\bpleura\w*|\bpericardi\w*", _I)
_MALIGNANT_EFFUSION = re.compile(r"\bmalignant\s+(?:\w+\s+){0,3}effusions?\b", _I)
_EFFUSION = re.compile(r"\beffusions?\b", _I)
_ORGANS = {   # 胸外器官系統
    "bone": re.compile(r"\bvertebr\w*|\bspin(?:e|al)\b|\bribs?\b|\bstern(?:um|al)\b|\bclavic\w*|\bscapul\w*|\bbon(?:e|es|y)\b"
                       r"|\bosseous\b|\b[CTL][0-9]{1,2}\b|\bhumer\w*|\bfemur\b|\bpelvic\s+bone\b|\bili(?:um|ac)\b", _I),
    "liver": re.compile(r"\bliver\b|\bhepatic\b", _I),
    "adrenal": re.compile(r"\badrenals?\b", _I),
    "brain": re.compile(r"\bbrain\b|\bcerebr\w*|\bintracranial\b", _I),
    "kidney": re.compile(r"\bkidneys?\b|\brenal\b", _I),
    "spleen": re.compile(r"\bspleen\b|\bsplenic\b", _I),
    "pancreas": re.compile(r"\bpancrea\w*", _I),
    "soft": re.compile(r"\bsubcutaneous\b|\bsoft\s+tissue\b|\bmuscle\b|\bskin\b", _I),
    "thyroid": re.compile(r"\bthyroid\b", _I),
    "peritoneum": re.compile(r"\bperitone\w*", _I),
}
_MANY = re.compile(r"\bmultiple\b|\bseveral\b|\bnumerous\b|\bdiffuse\b|\bmetastases\b|\bmets\b|\bbilateral\b|\bboth\b", _I)
_ONE = re.compile(r"\bsingle\b|\bsolitary\b", _I)
_OTHER_DISEASE = re.compile(r"\bcysts?\b|\bh(?:a)?emangioma\w*|\bstones?\b|\bfatty\b|\bfractur\w*|\bdegenerat\w*", _I)

# 寫到轉移、惡性、侵犯、縱隔肺門或淋巴結的發現，不能由醫師按一下就當成與分期無關。
# _INVASION 中只有 atelectasis 常是無關的（條狀塌陷），可以由醫師確認
_STAGING = re.compile("|".join(p.pattern for p in (_META, _CANCER, _NODE, _INVASION, _N1_SITE, _SUBCARINAL, _N2_SITE, _N3_SITE))
                      + r"|\bpalsy\b|\bparaly\w*|\bphrenic\b|\bplexus\b|\bhorner\w*|\bpancoast\b|\bSVC\b|\bvena\s+cava\b"
                        r"|\bencroach\w*|\bcut-?off\b|\bsatellite\b", _I)
_ATELECTASIS = re.compile(r"\batelecta\w*", _I)

# 允許清單：去掉這些字之後還有字，就是認不得的描述
_COMMON = (r"right|left|upper|middle|lower|lobes?|lungs?|pulmonary|lingula\w*|R[UML]L|L[UL]L|rt|lt|[RL]|the|an?|in|of|at|is|are|and|noted|seen"
           r"|likely|probabl[ey]|suspicious|suspected|suspicion|highly|suggest(?:ive|ing)|favou?r|consistent|compatible|for|with"
           r"|(?:micro)?nodul(?:es?|ar)|mass(?:es)?|like|tumou?rs?|lesions?|small|large|tiny|cm|mm|x|new|stable|size|about|measuring")
_PRIMARY_WORDS = re.compile(rf"\b(?:{_COMMON}|primary|bronchogenic|cancers?|\w*carcinoma|malignan(?:t|cy)|spiculated|lobulated|irregular|solid|ill|well|defined"
                            r"|cavitary|consolidation|heterogeneous(?:ly)?|enhanc(?:ing|ement|ed)|max(?:imal|imum)?|diameter|greatest|dimension"
                            r"|increas(?:ed|ing)|decreas(?:ed|ing)|prev|response|progression|unchanged|emphysema|solitary|single|calcifications?"
                            r"|anterior|posterior|apical|lateral|medial|basal|segment|GG[ON]s?|ground|glass|part(?:ial(?:ly)?)?|semi|sub|non)\b", _I)
_SAFE_NEGATIVE = re.compile(r"\b(?:no|without)\s+(?:evidence\s+of\s+)?(?:calcification|cavitation|(?:nodal\s+|distant\s+|lymph\s+node\s+)?metastas[ie]s)\b(?=\s*(?:$|[,;.]|with\b))", _I)
_SPREAD_WORDS = re.compile(rf"\b(?:{_COMMON}|meta|metasta(?:sis|ses|tic)|mets|seeding|malignant|(?:pleural|pericardial)|pleura|pericardium|effusions?"
                           r"|multiple|several|numerous|diffuse|bilateral|both|single|solitary|enlarged|change|osteoly?tic|(?:osteo)?(?:blastic|sclerotic)|lytic|destructive"
                           r"|lymph|nodes?|LNs?|LAPs?|(?:lymph)?adenopathy|nodal|hil(?:ar|um)|interlobar|peribronchial|intrapulmonary|mediastin(?:al|um)|subcarinal"
                           r"|paratracheal|prevascular|supraclavicular|scalene|T-(?:L|left)|spines?|glands?|GG[ON]s?|[0-9]+(?:st|nd|rd|th))\b", _I)
# 其他發現中與分期無關的（整項都認得才算）；不在這裡的一律當成可能有關
_HARMLESS_WORDS = re.compile(rf"\b(?:{_COMMON}|emphysema\w*|bronchiectasis|calcifi(?:ed|cations?)|granulomas?|cardiomegaly|coronary|artery|arteries|aort(?:a|ic)"
                             r"|atheroscleros\w*|atherosclerotic|spondylo\w*|scoliosis|degenerative|changes?|spines?|gallstones?|gallbladder|cysts?|renal|kidneys?|hepatic|liver"
                             r"|thyroid|fatty|heart|thoracic|lumbar|enlarged|mild|moderate|minimal|old|multiple|bilateral|both|apical|scars?|scarring|fibrotic|fibrosis|spurs?|osteophytes?)\b", _I)
_ANY_NEGATIVE = re.compile(r"\b(?:no|not|without|negative|nil|none|absent|neither|nor|denied|free)\b|\(\s*-\s*\)|(?:無|沒)", _I)

_FILL = r"(?:(?:evidence\s+of|definite|significant|obvious|gross|suspicious|abnormal|enlarged|visible)\s+)*"
_SITES = r"(?P<sites>(?:(?:mediastinal|hilar|axillary|supraclavicular|bilateral|pulmonary|regional|or|and)[\s,/]+)*)"
_SEEN = r"(?:\s+(?:is\s+|are\s+)?(?:seen|noted|found|identified))?\s*\.?"
_NO = r"\s*(?:there\s+(?:is|are)\s+)?(?:no|without)\s+"
_N0 = re.compile(rf"{_NO}{_FILL}{_SITES}{_FILL}(?:lymphadenopath\w*|adenopath\w*|LAPs?|(?:lymph\s*nodes?|L\.?Ns?)(?:\s+(?:metastas[ie]s|enlargement))?){_SEEN}", _I)
_PLAIN_NODE = re.compile(rf"{_NO}(?:evidence\s+of\s+)?(?:lymph\s*nodes?|L\.?Ns?){_SEEN}", _I)
_M0 = re.compile(rf"{_NO}{_FILL}(?:distant\s+)?metasta(?:sis|ses|tic\s+(?:lesions?|disease)){_SEEN}", _I)

_N0_M0 = re.compile(r"(.*?)\s*,?\s+(?:or|and|nor)\s+(?:no\s+)?((?:distant\s+)?metasta.*)", _I)

LABELS = {"RUL": "Right upper lobe", "RML": "Right middle lobe", "RLL": "Right lower lobe",
          "LUL": "Left upper lobe", "LLL": "Left lower lobe"}


@dataclass(frozen=True)
class Note:
    field: str          # modality、location、size、t、n、m
    filled: bool        # True：已自動勾選；False：沒有勾，或還要醫師確認
    text: str


Review = Literal["unrelated", "related"]          # 與分期無關；可能有關，由醫師自行勾選


@dataclass(frozen=True)
class Unclear:
    """看不懂、讓 T、N、M 留空的一項發現，請醫師確認是否與分期有關。"""
    id: str             # 由內容算出：內容改了，舊的答案就不適用
    text: str           # 醫師寫的內容，只給畫面顯示，不可寫入 log
    can_dismiss: bool   # False：寫到轉移、惡性、侵犯、縱隔肺門或淋巴結，只能自行勾選分期
    value: Review | None = None


@dataclass(frozen=True)
class Prefill:
    form: dict          # LungForm 的欄位（不含檢查日期與可填文字的欄位）
    notes: tuple[Note, ...] = ()
    errors: tuple[str, ...] = ()
    unclear: tuple[Unclear, ...] = ()


@dataclass(frozen=True)
class _Unit:
    """一個發現（同一肺葉的幾行是一個）。"""
    text: str
    lobes: frozenset[str]
    lung: bool
    items: tuple[str, ...]
    sizes: tuple[Size, ...] = ()

    @property
    def sides(self) -> set[str]:
        sides = {side_of(lobe) for lobe in self.lobes} or find_sides(self.text, letters=True)
        return {"right", "left"} if "bilateral" in sides else sides


def _affirmed(text: str) -> str:
    return _NEGATED.sub(" ", text)


def _unknown_words(text: str, allowed: re.Pattern) -> bool:
    return bool(re.search(r"[^\W\d_]", allowed.sub(" ", re.sub(r"([0-9])\s*(?:mm|cm)\b", r"\1 ", text, flags=_I))))


def _plain_primary(u: _Unit) -> bool:
    """原發病灶的描述每個字都認得：沒有侵犯、空洞大小、衛星結節等其他內容。"""
    return not _unknown_words(_SAFE_NEGATIVE.sub(" ", u.text), _PRIMARY_WORDS)


def _plain_spread(text: str) -> bool:
    for pattern in _ORGANS.values():
        text = pattern.sub(" ", text)
    return not _unknown_words(text, _SPREAD_WORDS)


def _harmless(u: _Unit) -> bool:
    """與分期無關的發現（肺氣腫、鈣化結節、囊腫…）：整項都認得，而且去掉良性描述後沒有病灶。"""
    rest = re.sub(r"\bcysts?\b", " ", _BENIGN.sub(" ", u.text), flags=_I)
    return not _unknown_words(u.text, _HARMLESS_WORDS) and not _LESION.search(rest)


def _units(interp: Interpretation) -> list[_Unit]:
    parsed = interp.parsed
    out = [_Unit(", ".join(f.items), frozenset(_location(f.lobes)), True, f.items, f.sizes) for f in parsed.findings]
    places = parsed.places or (None,) * len(parsed.other)
    for text, place in zip(parsed.other, places):
        lobes = _location(find_lobes(text))
        lung = bool(lobes) or bool(place and place.section == LUNGS) or bool(re.search(r"\blungs?\b|\bpulmonary\b", text, _I))
        out.append(_Unit(text, frozenset(lobes), lung, (text,)))
    return out


def _location(lobes) -> set[str]:
    return {"LUL" if lobe == "Lingula" else lobe for lobe in lobes}   # 勾選表沒有 lingula，屬左上葉


# ---------- 轉移 ----------

@dataclass
class _Spread:
    """整份輸入中確定的轉移，以及看不出來的地方。"""
    organs: dict[str, list[str]]                 # 胸外器官 → 描述的文字
    nodes: list[str]
    lungs: list[_Unit]
    clean: list[_Unit]                           # 確定的轉移，整項都看得懂
    pleura: bool = False
    unsure_n: bool = False
    unsure_m: bool = False


def _spread(units: list[_Unit]) -> _Spread:
    found = _Spread({}, [], [], [])
    for u in units:
        text = _affirmed(u.text)
        doubts = (found.unsure_n, found.unsure_m)
        found.unsure_n = found.unsure_m = False
        # 確定的轉移：每個字都認得，而且整個發現沒有任何否定或不確定的寫法
        unsure = bool(_UNSURE.search(u.text) or _ANY_NEGATIVE.search(u.text)) or not _plain_spread(u.text)
        lesion = u.lung and bool(_LESION.search(text) or _CANCER.search(text))
        if _MALIGNANT_EFFUSION.search(text):
            if unsure or lesion and _LESION.search(text):
                found.unsure_m = True
            else:
                found.pleura = True
                found.clean.append(u)
        clauses = re.split(r"[,;]", text)
        for i, clause in enumerate(clauses):
            if not _META.search(clause):
                continue
            # 「T-L spine osteolytic change, likely meta」：部位寫在前一個子句
            scope = clause if _targets(clause) else ", ".join(clauses[:i + 1])
            targets = _targets(scope)
            if targets == _targets(text):        # 整項只說這個部位：數量可能寫在後面（metastasis, single）
                scope = text
            node, organs = "node" in targets, targets & _ORGANS.keys()
            # 和肺部病灶寫在同一項時，側別、單一或多處可能說的是病灶
            if unsure or (lesion and targets) or ("soft" in targets and len(organs) > 1) or (organs and _OTHER_DISEASE.search(scope)) or (node and _FAR_NODE.search(scope)):
                found.unsure_n |= node
                found.unsure_m |= not node or len(targets) > 1 or bool(_FAR_NODE.search(scope))
                continue
            if node:
                # 同一句還寫了別的器官時，側別可能是別的器官的
                found.nodes.append("" if len(targets) > 1 else scope)
            if "pleura" in targets:
                found.pleura = True
            for organ in organs:
                found.organs.setdefault(organ, []).append(scope)
            if not targets:
                if u.lung:
                    found.lungs.append(u)
                else:
                    found.unsure_m = True
        if _META.search(text) and not (found.unsure_n or found.unsure_m):
            found.clean.append(u)
        found.unsure_n, found.unsure_m = found.unsure_n or doubts[0], found.unsure_m or doubts[1]
    return found


def _others(primary: _Unit | None, units: list[_Unit], spread: _Spread) -> list[_Unit]:
    """原發病灶、確定的轉移、與分期無關的以外，其餘可能影響分期的發現。"""
    return [u for u in units if u is not primary and u not in spread.clean and not _harmless(u)]


def _blocks_t(u: _Unit) -> bool:
    return not _outside_lung(u)


def _blocks_n(u: _Unit) -> bool:
    return not _plain_spread(u.text)


def _blocks_m(u: _Unit) -> bool:
    """淋巴結由 N 處理；單純的積液另外提醒；其他看不懂或沒有結論的發現（肝結節、惡性描述）不猜。"""
    return not (_plain_spread(u.text) and not _CANCER.search(u.text) and not _targets(u.text) & _ORGANS.keys()
                and (_NODE.search(u.text) or _EFFUSION.search(u.text)) and not u.lung)


def _unclear(primary: _Unit | None, units: list[_Unit], lesions: list[_Unit], spread: _Spread) -> dict[str, _Unit]:
    """要請醫師確認的發現（id → 發現）。看不出原發病灶時不列肺部病灶：不能靠略過其他病灶決定哪個是原發。"""
    return {_unit_id(u): u for u in _others(primary, units, spread)
            if (_blocks_t(u) or _blocks_n(u) or _blocks_m(u)) and not (primary is None and u in lesions)}


def _unit_id(u: _Unit) -> str:
    return hashlib.sha256(repr((sorted(u.lobes), u.lung, u.items)).encode()).hexdigest()[:16]


def _shown(u: _Unit) -> str:
    """「RUL: opacity」的內容不含肺葉，顯示時補上。"""
    return u.text if not u.lobes or _location(find_lobes(u.text)) == u.lobes else f"{'/'.join(sorted(u.lobes))}: {u.text}"


def _outside_lung(u: _Unit) -> bool:
    """看得懂、和 T 無關的肺外發現（淋巴結、肝結節、肋膜積液）；縱隔或肺門腫塊不算。"""
    site = any(p.search(u.text) for p in (_N1_SITE, _N2_SITE, _SUBCARINAL, _N3_SITE))
    return not u.lung and _plain_spread(u.text) and (bool(_NODE.search(u.text)) or not site)


def _targets(text: str) -> set[str]:
    out = {name for name, pattern in _ORGANS.items() if pattern.search(text)}
    if _NODE.search(text):
        out.add("node")
    if _PLEURA.search(text):
        out.add("pleura")
    return out


# ---------- 原發病灶 ----------

def _is_metastasis(u: _Unit) -> bool:
    """這個病灶本身是轉移（mass with bone metastasis 說的是骨頭，不算）。"""
    text = _affirmed(u.text)
    return bool(_META.search(text)) and not _targets(text) and not _UNSURE.search(u.text)


def _lesions(units: list[_Unit]) -> list[_Unit]:
    """肺部的局部病灶；直接寫良性或鈣化的結節不算。"""
    def lesion(u: _Unit) -> bool:
        text = _BENIGN.sub(" ", _affirmed(u.text))
        return bool(_LESION.search(text) or u.lobes and _CANCER.search(text))
    return [u for u in units if u.lung and lesion(u)]


def _primary(lesions: list[_Unit]) -> _Unit | None:
    candidates = [u for u in lesions if not _is_metastasis(u)]
    marked = [u for u in candidates if _CANCER.search(_affirmed(u.text)) and not _UNSURE.search(u.text)]
    chosen = marked if marked else candidates
    if len(chosen) != 1 or not chosen[0].lobes or _treated(chosen[0]):
        return None
    return chosen[0]


def _treated(u: _Unit) -> bool:
    return bool(re.search(r"(?<!\w)s/p(?!\w)|\bstatus\s+post\b|\bresect\w*|\w+ectomy\b", u.text, _I))


def _several(u: _Unit) -> bool:
    return len(_COUNT.findall(u.text)) > 1 or bool(_PLURAL.search(u.text))


def _size_cm(u: _Unit) -> str | None:
    """目前大小的最大徑（cm）。只有一個大小、而且確定是這個病灶的才用。"""
    if len(u.sizes) != 1 or not _plain_primary(u) or _several(u) or _targets(_affirmed(u.text)) or _SIZE_UNCLEAR.search(u.text) or re.search(r"[0-9]\s*,\s*[0-9.]+\s*(?:mm|cm)", u.text):
        return None
    numbers = [f"0{n}" if n.startswith(".") else n for n in re.findall(r"[0-9]*\.?[0-9]+", u.sizes[0].value)]
    largest = max(numbers, key=Decimal)
    if Decimal(largest) == 0:
        return None
    if u.sizes[0].unit == "cm":
        return largest
    text = format(Decimal(largest) / 10, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


# ---------- T、N、M ----------

def _t(primary: _Unit | None, size: str | None, units: list[_Unit], lesions: list[_Unit], spread: _Spread) -> tuple[list[str], Note]:
    def blank(why: str) -> tuple[list[str], Note]:
        return [], Note("t", False, f"T：{why}，請自行勾選")

    if primary is None:
        return blank("看不出原發病灶")
    side = next(iter(primary.sides)) if len(primary.sides) == 1 else None
    satellites = [u for u in spread.lungs if u is not primary]
    other_lobe = [u for u in satellites if any(side_of(lobe) == side and lobe not in primary.lobes for lobe in u.lobes)]
    unknown = [u for u in lesions if u is not primary and not _is_metastasis(u)]
    invasion = any(_INVASION.search(_affirmed(u.text)) for u in units)
    if other_lobe and len(primary.lobes) == 1:   # 已是最高的 T4，不受大小與侵犯影響
        by_size = [_size_option(size)] if size and not _SUBSOLID.search(primary.text) else []
        return [*by_size, "T4_nodule"], Note("t", True, "T：T4（同側不同肺葉的轉移結節），請確認有沒有其他要勾的條件")
    if _several(primary) or unknown or any(u.lobes & primary.lobes or not u.lobes for u in satellites):
        return blank("還有其他肺部病灶，看不出是不是衛星結節")
    if len(primary.lobes) > 1:
        return blank("病灶跨幾個肺葉（侵犯鄰近肺葉至少 T2a）")
    if any(_blocks_t(u) for u in _others(primary, units, spread)):
        return blank("其他發現看不出會不會影響 T")
    if invasion:
        return blank("寫了可能影響 T 的描述（侵犯、塌陷、支氣管等）")
    if not _plain_primary(primary):
        return blank("原發病灶還寫了其他描述，看不出會不會影響 T")
    if _SUBSOLID.search(primary.text):
        return blank("毛玻璃或部分實質病灶要依實質部分的大小判定")
    if size is None:
        return blank("沒有可用的大小")
    return [_size_option(size)], Note("t", True, f"T：{t_by_size(size)}（只依大小；有侵犯或衛星結節時請修改）")


def _size_option(size: str) -> str:
    t = t_by_size(size)
    return f"{t}_size" if t in ("T3", "T4") else t


def _n_of(scope: str, side: str | None) -> str | None:
    if _N3_SITE.search(scope):
        return "N3"
    sides = find_sides(scope, letters=True)
    near = bool(_N1_SITE.search(scope))
    middle = bool(_N2_SITE.search(scope))
    if side and (near or middle) and ("bilateral" in sides or sides - {side}):
        return "N3"
    if side and sides == {side} and (near or middle):
        return "N2" if middle or _SUBCARINAL.search(scope) else "N1"
    return "N2" if _SUBCARINAL.search(scope) and not near and not middle else None


def _n(primary: _Unit | None, units: list[_Unit], spread: _Spread, negatives: list[str]) -> tuple[list[str], Note]:
    # 提到淋巴結或縱隔、肺門，但沒有說是轉移（包括「paratracheal lesion」）
    described = any(p.search(_affirmed(u.text)) and not _META.search(_affirmed(u.text))
                    for u in units for p in (_NODE, _N1_SITE, _N2_SITE, _SUBCARINAL, _N3_SITE))
    unclear = [u for u in _others(primary, units, spread) if _blocks_n(u)]
    if unclear and not any(_n_of(s, None) == "N3" for s in spread.nodes):
        return [], Note("n", False, "N：其他發現看不出會不會影響 N，請自行勾選")
    if spread.nodes:
        side = next(iter(primary.sides)) if primary and len(primary.sides) == 1 else None
        found = [_n_of(scope, side) for scope in spread.nodes]
        best = max((n for n in found if n), default=None)
        contradicted = any(_is_n0(t) for t in negatives)
        if best and not contradicted and (best == "N3" or None not in found and not spread.unsure_n and not described):
            if best == "N2":
                return [], Note("n", False, "N：N2，請選 N2a（單站）或 N2b（多站）")   # 範例只勾細項
            return [best], Note("n", True, f"N：{best}")
        return [], Note("n", False, "N：看不出淋巴結轉移的側別、位置，或還有其他淋巴結，請自行勾選")
    if described or spread.unsure_n:
        return [], Note("n", False, "N：寫了淋巴結，但看不出是不是轉移，請自行勾選")
    if any(_is_n0(t) for t in negatives):
        return ["N0"], Note("n", True, "N：N0")
    return [], Note("n", False, "N：沒有寫淋巴結的結論，請自行勾選（寫 No lymphadenopathy 會勾 N0）")


def _is_n0(text: str) -> bool:
    m = _N0.fullmatch(text)
    if not m or _PLAIN_NODE.fullmatch(text):
        return False
    sites = m.group("sites").lower()
    named = re.search(r"mediastinal|hilar|axillary|supraclavicular", sites)
    return not named or "mediastinal" in sites and "hilar" in sites    # 只寫一處時，其他地方不知道


def _m(primary: _Unit | None, units: list[_Unit], spread: _Spread, negatives: list[str], effusion: bool) -> tuple[list[str], Note]:
    def blank(why: str) -> tuple[list[str], Note]:
        return [], Note("m", False, f"M：{why}，請自行勾選")

    m0 = any(_M0.fullmatch(t) for t in negatives)
    side = next(iter(primary.sides)) if primary and len(primary.sides) == 1 else None
    lungs = [u for u in spread.lungs if u is not primary]
    contralateral = bool(side) and any(u.sides - {side} for u in lungs)
    unclear_lung = primary in spread.lungs or any(not u.sides for u in lungs) or bool(lungs and not side)
    if m0 and (spread.organs or spread.pleura or lungs or spread.unsure_m or unclear_lung):
        return blank("有的地方寫沒有轉移，有的地方寫了轉移")
    unclear = [u for u in _others(primary, units, spread) if _blocks_m(u)]
    if len(spread.organs) > 1:
        return ["M1c2"], Note("m", True, "M：M1c2（多個器官的胸外轉移）")
    if spread.unsure_m or unclear_lung:
        return blank("寫了轉移，但不確定或看不出位置")
    if unclear or primary and _targets(primary.text):
        return blank("其他發現看不出是不是轉移")
    if spread.organs:
        scopes = next(iter(spread.organs.values()))
        many, one = any(_MANY.search(s) for s in scopes), any(_ONE.search(s) for s in scopes)
        if many and not one:
            return ["M1c1"], Note("m", True, "M：M1c1（單一器官的多處胸外轉移）")
        if one and not many and len(scopes) == 1:
            return ["M1b"], Note("m", True, "M：M1b（單一胸外轉移）")
        return blank("看不出胸外轉移是單一還是多處（M1b 或 M1c1）")
    if spread.pleura or contralateral:
        return ["M1a"], Note("m", True, "M：M1a")
    if m0:
        return ["M0"], Note("m", True, "M：M0" + ("（寫了積液，請確認不是惡性積液）" if effusion else ""))
    if any(_EFFUSION.search(_affirmed(u.text)) for u in units):
        return blank("寫了積液，看不出是不是惡性")
    return blank("沒有寫遠端轉移的結論（寫 No distant metastasis 會勾 M0）")


def _split_negative(text: str) -> list[str]:
    """「No lymphadenopathy or distant metastasis」是 N0 也是 M0；前半不是淋巴結的結論就不拆。"""
    m = _N0_M0.fullmatch(text)
    return [m.group(1), f"No {m.group(2)}"] if m and _is_n0(m.group(1)) else [text]


# ---------- 主流程 ----------

def prefill(text: str, answers: dict[str, str] | None = None, reviews: dict[str, Review] | None = None) -> Prefill:
    """reviews：醫師對看不懂的發現的答案（Unclear.id → 答案）；只有這次仍列出、而且可以略過的才採用。"""
    form: dict = {"modality": [], "location": [], "size": None, "size_cm": None, "t": [], "n": [], "m": []}
    interp = interpret(text, answers)
    if interp.parsed.errors:
        return Prefill(form, errors=interp.parsed.errors)

    units = _units(interp)
    lesions = _lesions(units)
    primary = _primary(lesions)
    spread = _spread(units)
    reviews = reviews or {}
    asked = _unclear(primary, units, lesions, spread)
    unclear = tuple(Unclear(key, _shown(u), ok := not _STAGING.search(_ATELECTASIS.sub(" ", u.text)), reviews.get(key) if ok else None)
                    for key, u in asked.items())
    dismissed = [asked[q.id] for q in unclear if q.value == "unrelated"]
    effusion = any(_EFFUSION.search(_affirmed(u.text)) for u in units)   # 略過的積液也要提醒
    if dismissed:                                # 原發病灶不在 asked 內，不會因此改變
        units = [u for u in units if u not in dismissed]
        lesions = [u for u in lesions if u not in dismissed]
        spread = _spread(units)
    # 「No A, B」看不出 B 有沒有、還沒回答時，否定句都不採用
    pending = any(q.id.startswith("negative:") and q.value in (None, "skip") for q in interp.questions)
    unconfirmed = [n.text.split(": ", 1)[1].rstrip("]") for n in interp.negatives if n.text.startswith(f"[{UNCONFIRMED}")]
    negatives = [] if pending or unconfirmed else [t for n in interp.negatives for t in _split_negative(n.text)]

    notes = [Note("modality", True, "Imaging Modality：CT")]
    form["modality"] = ["CT"]                    # 本系統只做胸部 CT
    if primary is None:
        notes.append(Note("location", False, "Location：看不出哪一個是原發病灶，請自行勾選（可在原發病灶寫 lung cancer 與肺葉）"))
    elif len(primary.lobes) > 1:
        notes.append(Note("location", False, "Location：病灶跨幾個肺葉，請自行勾選"))
    else:
        form["location"] = sorted(primary.lobes)
        notes.append(Note("location", True, f"Location：{LABELS[form['location'][0]]}"))

    size = _size_cm(primary) if primary else None
    if size:
        form["size"], form["size_cm"] = "measurable", size
        notes.append(Note("size", True, f"Size：{size} cm"))
    else:
        notes.append(Note("size", False, "Size：看不出原發病灶目前的大小，請自行填寫"))

    form["t"], t_note = _t(primary, size, units, lesions, spread)
    form["n"], n_note = _n(primary, units, spread, negatives)
    form["m"], m_note = _m(primary, units, spread, negatives, effusion)
    if not all(_harmless(_Unit(t, frozenset(), False, (t,))) for t in unconfirmed):    # 認得出與分期無關的才不影響
        why = "有發現看不出是有還是沒有，可能影響分期，請先確認，或自行勾選"
        form["t"], form["n"], form["m"] = [], [], []
        t_note, n_note, m_note = (Note(k, False, f"{k.upper()}：{why}") for k in "tnm")
    return Prefill(form, (*notes, t_note, n_note, m_note), unclear=unclear)
