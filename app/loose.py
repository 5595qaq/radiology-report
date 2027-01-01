"""寬鬆輸入：一行寫一個發現，不必寫「名稱:」（docs/decisions.md 2026/12/29）。只用規則，不交給 LLM。

    non-contrast                                  → 顯影劑
    Stable calcified nodules in LUL               → 肺葉（Lungs 段）
    No cardiomegaly                               → 否定句：照印在該部位的段落
    S/P vertebroplasty of wedge deformity of T12  → Chest Wall and Bones

原本的「RUL: …」「CMP: …」「other: …」「rec: …」照舊，由 app/keywords.py 解析；寫了「格式:」就完全照舊寫法。
資訊不足或有兩種意思時不猜，列成問題（Question）請醫師回答；沒回答就照原文處理並提醒。
同一份輸入＋同一組答案永遠得到同樣的結果；伺服器不保存答案，前端每次一起送。
問題與提醒只寫行號與固定文字，不回填輸入內容（spec「Log」）；錯字提醒的字取自詞表。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

import yaml

from app.anatomy import find_lobes, find_sides, side_of
from app.keywords import CHECKS_PATH, LOBES, UNIFIED, LobeFinding, ParsedKeywords, Place, normalize_date, parse_keywords, sizes_of
from app.phrases import is_phrase_item

_I = re.IGNORECASE
SKIP = "skip"
MAX_LINE = 1000                    # 一行超過就不分析，照原文放 Others（避免比對太久）
MAX_OPEN = 3                       # 同時顯示的未回答問題數
LUNGS, HEART, PLEURA, AIRWAYS = "lungs", "heart_great_vessels", "pleura", "airways"
NODES, BONES, ABDOMEN = "lymph_nodes", "chest_wall_bones", "upper_abdomen"

# ---------- 詞表（待醫師確認） ----------

# checks.yaml 的錯字取自現有報告；這裡是輸入時另外看到的
_TYPOS: dict[str, str] = {**yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["misspellings"],
                          "meduastinum": "mediastinum", "mediastium": "mediastinum", "bronchietasis": "bronchiectasis",
                          "cardiomegally": "cardiomegaly", "effussion": "effusion", "noduel": "nodule"}
# 可能是筆誤、但不能確定：只提醒，不改字
_PIN_TAIL = re.compile(r"\bpin[\s-]*tails?\b", _I)
_TYPO = re.compile(r"\b(" + "|".join(map(re.escape, _TYPOS)) + r")\b", _I)

_LUNG = re.compile(r"\b(?:micro)?nodul\w*|\bmass(?:es)?\b|\btumou?rs?\b|\blesions?\b|\bGG[ON]s?\b|\bground[- ]glass\b|\bconsolidat\w*"
                   r"|\bopacit\w*|\binfiltrat\w*|\bcavit\w*|\bbronchiect\w*|\bemphysem\w*|\bfibro\w*|\batelecta\w*"
                   r"|\breticul\w*|\bhoneycomb\w*|\binterstitial\b|\btree[- ]in[- ]bud\b|\bbulla\w*|\bscar\w*|\bpneumoni\w*"
                   r"|\blungs?\b|\bpulmonary\b|\bgranuloma\w*|\bpatch\w*|\bmosaic\b|\bair[- ]trapping\b", _I)
_SECTIONS = [  # 依序比對；一行可屬多個部位
    (NODES, re.compile(r"\blymph\w*|\bL\.?\s?Ns?\b|\badenopath\w*|\bLAPs?\b|\bmediastin\w*|\bhilar\b|\bthym\w*", _I)),
    (BONES, re.compile(r"\bvertebr\w*|\bspin(?:e|al)\b|\bribs?\b|\bstern(?:um|al)\b|\bclavic\w*|\bscapul\w*|\bbon(?:e|es|y)\b"
                       r"|\bosseous\b|\bfractur\w*|\bspondyl\w*|\bscoliosis\b|\bwedge\s+deformit\w*|\bchest\s+wall\b"
                       r"|\bmastectom\w*|\bbreasts?\b|\b[CTL][0-9]{1,2}\b", _I)),
    (HEART, re.compile(r"\bcardi\w*|\bheart\b|\bpericardi\w*|\bcoronary\b|\baort\w*|\baneurysm\w*|\batheroscler\w*"
                       r"|\bpulmonary\s+(?:arter\w*|embol\w*)|\bembolism\b|\bCABG\b|\bpacemaker\b|\bvalv\w*", _I)),
    (PLEURA, re.compile(r"\bpleural?\s+(?:effusion|thicken|plaque|nodul|mass|calcif)\w*|\bpneumothora\w*|\bh(?:a)?emothora\w*"
                        r"|\bPTX\b|\bhydrothora\w*|\bempyema\b|(?<!pericardial )(?<!parapneumonic )\beffusions?\b|\bpleural\s+(?:or|and)\s+pericardial\b", _I)),
    (AIRWAYS, re.compile(r"\btrache\w*|\bmain\s+bronch\w*|\bendobronchial\b|\bcarina\w*", _I)),
    (ABDOMEN, re.compile(r"\bliver\b|\bhepat\w*|\badrenal\w*|\bspleen\b|\bsplen\w*|\bkidneys?\b|\brenal\b|\bgallbladder\b"
                         r"|\bgallstones?\b|\bpancrea\w*|\bstomach\b|\bgastr\w*|\bbiliary\b|\bcholecyst\w*", _I)),
]
# mediastinal pleura 是肋膜的一部分，不是縱隔或淋巴結；「mediastinal and pleural metastases」是兩個部位，不算
_PLEURAL_SURFACE = r"(?:mediastinal|costal|diaphragmatic|visceral|parietal)"
_MEDIASTINAL_PLEURA = re.compile(rf"\bmediastinal(?=(?:\s*(?:,|/|&|\band\b|\bor\b)\s*{_PLEURAL_SURFACE})*\s+pleura)", _I)
# 換行斷在 mediastinal｜pleura 中間；「pleura: …」「Pleura unremarkable」「Pleura thickening」是另一項
_WRAPPED_PLEURA = re.compile(rf"\b{_PLEURAL_SURFACE}\s*$", _I)
_PLEURA_FIRST = re.compile(r"\s*pleurae?(?:\s*(?:[,;.，；。]|$)|\s+(?:and|or|with|suspicious|suggest\w*|consistent|compatible|likely|probably"
                           r"|favou?r\w*|r/o|rule\s+out|in|at|of|on)\b)", _I)
_NECK = re.compile(r"\bthyroid\w*", _I)                     # 沒有對應段落，直接放 Others，不必提醒

_LUNG_SURGERY = re.compile(r"\bVATS\b|\bthoracotom\w*|\bwedge\s+resect\w*|\blobectom\w*|\bsegmentectom\w*|\bpneumonectom\w*", _I)
_SURGERY = re.compile(_LUNG_SURGERY.pattern + r"|\bresect\w*|\bsurg\w*|\boperat\w*|\bop\b|\bstitch\w*|\bsutur\w*|\bstaple\w*", _I)
_AFTER = re.compile(r"\b(?:s/p|status[- ]post|post|after|following)\s+", _I)
# 單寫 wedge（s/p RUL wedge）；wedge-shaped、wedge in shape、wedge deformity 等是形狀或脊椎，不是手術
_BARE_WEDGE = re.compile(r"\bwedge\b(?![\s-]*(?:in\s+|of\s+)?(?:shap|like|config|morpholog|appearance|margin|deform|compress|fractur|collaps|opaci|densit"
                         r"|consolid|infarct|infiltrat|atelecta|defect|area))", _I)
_WEDGE_BREAK = re.compile(r"[,;&]|\b(?:and|with)\b|" + _AFTER.pattern, _I)
# 切除與否有兩種意思的只有局部病灶；支氣管擴張這類不會問
_FOCAL = re.compile(r"\b(?:micro)?nodul\w*|\bmass(?:es)?\b|\btumou?rs?\b|\blesions?\b|\bGG[ON]s?\b|\bcancers?\b|\w*carcinoma\w*", _I)
_STILL_THERE = re.compile(r"\brecur\w*|\bresidual\b|\bnew(?:ly)?\b|\bstable\b|\bunchanged\b|\b(?:in|de)creas\w*|\bprogress\w*", _I)

# 行尾停在形容詞或連接詞：句子可能接到下一行
_UNFINISHED = re.compile(r"\b(?:reticular|patchy|calcified|spiculated|ill[- ]defined|linear|multiple|small|tiny|subcentimeter"
                         r"|focal|diffuse|irregular|solid|ground[- ]glass|mild|and|with|of|in|the)\s*,?\s*$", _I)
_COMPARISON = re.compile(r"\bstable\b|\bunchanged\b|\bno\s+(?:interval\s+)?change\b|\bnew(?:ly)?\b|\binterval\b|\bprev\b"
                         r"|\b(?:in|de)creas\w*\s+(?:in\s+)?size\b|\bprogress\w*|\bregress\w*|\bno\s+(?:\w+\s+)*growth\b", _I)

# contrast 後面接這些字時在描述發現（No contrast extravasation），不是檢查方式
_CONTRAST_FINDING = r"(?!\s+(?:enhancement|extravasation|leak\w*|filling|uptake|pooling|reaction)\b)(?:\s+(?:medium|media|agent|material)\b)?"
_NO_CONTRAST = re.compile(rf"\bnon[- ]?contrast\w*|\b(?:without|no)\s+(?:iv\s+|intravenous\s+)?contrast\b{_CONTRAST_FINDING}|\bcontrast\s*:?\s*\(\s*-\s*\)"
                          r"|\bunenhanced\b|\bNCCT\b|\bC\s?\(\s?-\s?\)|\bC-(?![\w-])|(?:無|沒打|沒有打|未打)顯影劑?", _I)
_CONTRAST = re.compile(rf"\b(?:with|post)[- ]+(?:iv\s+|intravenous\s+)?contrast\b{_CONTRAST_FINDING}|\bcontrast[- ]enhanced\b"
                       r"|\bcontrast\s+(?:chest\s+)?CT\b|\bCECT\b|\bC\s?\(\s?\+\s?\)|\bC\+|(?:有打?|打)顯影劑?", _I)
_CT_WORD = r"(?:(?:HR)?CT|of|the|chest|thorax|scan|exam\w*|iv|and|report)"
_CT_WORDS = re.compile(rf"\b{_CT_WORD}\b|[\s().,:;\-]", _I)
_COMMAND = re.compile(r"\s*(?:please\s+)?(?:write|generate|create|make|draft|give)\b.*?\breport\b(?:\s+(?:of|for|on)\b)?", _I)
_WORD_LIMIT = re.compile(r"\(?\s*\b(?:in|within|about)?\s*[0-9]+\s*words?\b\s*\)?", _I)
# 寫在最前面的檢查方式：「non-contrast CT of chest, …」
_LEADING_TECHNIQUE = re.compile(rf"[\s,.:;()]*(?:{_CT_WORD}\s+)*(?:{_NO_CONTRAST.pattern}|{_CONTRAST.pattern})(?:\s+{_CT_WORD}\b)*[\s,.:;)]*", _I)

# 「No interval growth of RUL nodule」說的是病灶沒變，不是沒有病灶；「No. 1 nodule」是編號
_NOT_ABOUT_CHANGE = (r"(?!\s+(?:(?:evidence\s+of|interval|significant|definite|obvious|gross|other|further|apparent|remarkable)\s+)*"
                     r"(?:changes?|growth|increas\w*|decreas\w*|progress\w*|regress\w*|interval\s+enlargement)\b)")
_NEGATIVE = re.compile(rf"\s*(?:there\s+(?:is|are)\s+)?(?:no(?!\s*\.?\s*[0-9]+(?![0-9.]|\s*(?:mm|cm)\b))|nil|neither|without|absence\s+of|negative\s+for)\b{_NOT_ABOUT_CHANGE}", _I)
# 寫在後面的否定：Pleural effusion (-)、LAP: no、… not seen
_TRAILING_NO = re.compile(r"\s*(.*?\S)\s*(\(\s*-\s*\)|:\s*(?:no|none|nil|negative|absent|\(?-\)?)|\b(?:(?:is|are|was|were)\s+)?(?:not\s+(?:seen|noted|found|identified|present|detected|evident|visible)|absent))[\s.]*", _I)
# 整行都是正常的描述才算（Heart size is not normal、upper limit of normal、Clear cell carcinoma 都不算）
_NORMAL = re.compile(r"\b(?:normal|unremarkable|clear|patent|intact)\b", _I)
_NOT_ENLARGED = re.compile(r"\s*(?:the\s+)?(?:heart|(?:(?:mediastinal|hilar|axillary|supraclavicular)\s+(?:(?:and|or)\s+)?)*(?:lymph\s+nodes?|L\.?Ns?))"
                           r"\s+(?:(?:is|are)\s+)?not\s+(?:significantly\s+)?enlarged[\s.]*", _I)
_NORMAL_REST = re.compile(r"\b(?:normal|unremarkable|clear|patent|intact|range|major|thorax|thoracic|cage|bony|ribs?|sternum|vertebra[el]?|bod(?:y|ies)|thyroid"
                          r"|lymph|nodes?|mediastinal|hil(?:ar|a|um)|pericardium|heart|cardiac|size|shape|contour|calib(?:er|re)|tracheas?|main|bronch(?:i|us)|airways?|lungs?"
                          r"|fields?|mediastinum|pleurae?|liver|spleen|kidneys?|adrenals?|glands?|gallbladder|pancreas|aorta|great|vessels?|bones?|osseous"
                          r"|structures?|chest\s+wall|spine|upper\s+abdom\w*|organs?|visualized|within|limits|both|bilateral(?:ly)?|grossly|otherwise|appears?"
                          r"|is|are|the|of|and|in)\b|[\s.,:]", _I)
_BUT = re.compile(r"\b(?:but|however|except)\b", _I)
_LN_SITE = r"(?:(?:mediastinal|mediastinum|hilar|axillary|supraclavicular)(?:\s*(?:,|/|\bor\b|\band\b)\s*|\s+))*"
_NEGATED_IN = [  # 否定的內容屬於哪一段
    (HEART, re.compile(r"\bcardiomegaly\b|\b(?:heart|cardiac)\s+enlargement\b|\benlarged\s+heart\b"
                       r"|\b(?:pleural\s+(?:or|and)\s+)?pericardial\s+effusions?\b|\b(?:thoracic\s+)?aortic\s+aneurysms?\b", _I)),
    (NODES, re.compile(rf"\bmediastin(?:al|um)\s+mass(?:es)?\b|\b(?:enlarged\s+)?{_LN_SITE}(?:lymphadenopath\w*|LAPs?\b)"
                       rf"|\benlarged\s+{_LN_SITE}(?:lymph\s*nodes?|L\.?Ns?)\b", _I)),
    (PLEURA, re.compile(r"\bpleural\s+(?:effusions?|thickening|nodularity)\b|\bpleural\s+(?:or|and)\s+pericardial\s+effusions?\b", _I)),
    (LUNGS, re.compile(r"\b(?:(?:pulmonary|lung)\s+)?(?:nodules?|mass(?:es)?)\b|\bconsolidations?\b", _I)),
    (BONES, re.compile(r"\bchest\s+wall\s+mass(?:es)?\b|\b(?:lytic|sclerotic|bone|bony|osseous)\s+lesions?\b", _I)),
    (ABDOMEN, re.compile(r"\b(?:liver|hepatic|adrenal)\s+(?:nodules?|mass(?:es)?|lesions?)\b", _I)),
]
_FILLER = re.compile(r"\b(?:there|is|are|no|without|absence|negative|nil|neither|any|for|evidence|of|definite|significant|obvious|gross|suspicious"
                     r"|or|and|nor|the|a|an|in|noted|seen|both|bilateral|lungs?|chest)\b|[\s.,/;]", _I)

_BULLET = re.compile(r"^\s*(?:[-•*·]\s+|[0-9]{1,2}[.)、]\s+)")
# 同一行寫了幾句：分號，或句點加空白；這些縮寫後面的句點不算（approx. 5 mm、Rt. lung、No. 1）
_SENTENCE = re.compile(r";\s*|(?<!\s)\.\s+(?=[A-Za-z0-9])")
_SHORT_FORM = re.compile(r"(?:^|[^A-Za-z])(?:[A-Za-z]|approx|ca|cf|vs|rt|lt|bil|bilat|no|st|dr|max|min|sup|inf|ant|lat|med|mod|sev|susp|prob|poss|incl|etc|e\.g|i\.e|L\.Ns?|dia|diam|ext|int|prev)$", _I)
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|June?|July?|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?"
_NAMED_DATE = rf"(?:{_MONTH}\s*[0-9]{{1,2}}(?:st|nd|rd|th)?\s*,?\s*[0-9]{{4}}|[0-9]{{1,2}}[\s\-]*{_MONTH}[\s,\-]*[0-9]{{4}}|[0-9]{{4}}[\s\-]*{_MONTH}[\s\-]*[0-9]{{1,2}})(?![0-9])"
_DATE = rf"(?:{_NAMED_DATE}|" r"(?:[0-9]{4}[\s./\-年]+[0-9]{1,2}[\s./\-月]+[0-9]{1,2}(?!\s*(?:mm|cm)\b)(?:\s*日)?|(?:19|20)[0-9]{6})(?![0-9]))"
_CMP_WORD = r"(?:to|with|the|chest|CT|study|exam|scan|dated?|prior|previous|on|from)"
# Comparison 可以寫在任何位置；日期前面可以有 CT chest dated 這類字
_CMP = re.compile(rf"\b(?:cmp|comparison|compar(?:ed?|ing)|prior|previous)\b\s*:?(?:\s*\b{_CMP_WORD}\b)*\s*({_DATE})[\s,.:]*", _I)
_CMP_KEY = re.compile(r"\b(?:cmp|comparison)\s*:\s*", _I)
_NO_PRIOR = re.compile(r"(?:none|nil|n/a|not\s+available|no\s+(?:prior|previous)(?:\s+(?:study|CT|exam\w*|images?))?(?:\s+available)?|無|沒有)[\s,.]*", _I)
_BAD_DATE = re.compile(r"[0-9][0-9./\-年月日]*[\s,.]*")
_MONTHS_LATER = r"(?:in\s+|after\s+)?[0-9]+(?:\s*(?:-|~|to)\s*[0-9]+)?\s*(?:months?|mos?|m|weeks?|w|years?|y)\b(?:\s+later\b)?"
_REC_INSIDE = re.compile(rf"(?:^|(?<=[\s,;.]))(?:rec(?:ommend\w*)?\s*:?\s*)?((?:suggest\w*\s+|advise\w*\s+)?(?:chest\s+CT\s+|CT\s+)?(?:f/u|follow[- ]?up)\s+(?:chest\s+)?(?:CT\s+)?{_MONTHS_LATER})[\s,.]*", _I)
_REC = re.compile(r"\s*(?:suggest\b|suggested\s+(?:f/u|follow|CT|chest)|recommend\w*|advised?\b).*$", _I)
# 接在前一個發現後面的判讀（RLL consolidation. Suggestive of pneumonia）
_INTERPRETING = re.compile(r"\s*(?:suggest(?:ive|ing|s)\b|(?:consistent|compatible)\s+with\b|suspicious\s+for\b|likely\b|probably\b|favou?r\w*\b|r/o\b|rule\s+out\b|ddx\b)", _I)
_DIFFERENTIAL = re.compile(r"(?<![\w/])(?:c/r/o|r/o|rule\s+out|ddx|d/d|differential)(?![\w/])", _I)
_HEADING = re.compile(r"\s*(?:findings?|impression|technique|procedure|study(?:\s+type)?|report|recommendations?)\s*(?::|\s-\s)\s*", _I)
_LOBE = r"(?:RUL|RML|RLL|LUL|LLL|Lingula)"
_INNER_KEY = re.compile(rf"(?<=\S)\s*(?:(?<=[\s,;.，；]))(?=(?:{_LOBE}(?:\s*[/,+&]\s*{_LOBE})*|other|rec|findings?|impression|recommendations?)\s*:)", _I)
# 全形英數與符號轉半形（中文輸入法）；標點另外補上空白
_PUNCTUATION = str.maketrans({**{chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)}, "，": ", ", "、": ", ", "：": ":", "；": "; ", "。": "; ", "（": "(", "）": ")", "\u3000": " "})
_AT_LINE = re.compile(r"第 ([0-9]+) 行")
# 真的描述了發現（不只是部位）：「fracture, left rib」的 left rib 只是部位
_FINDING_WORD = re.compile(_LUNG.pattern + r"|\bplasty\b|\w+plasty\b|\bdeformit\w*|\bcysts?\b|\bplates?\b|\bstones?\b|\w+stones?\b|\benlarg\w*"
                           r"|\bdilat\w*|\baneurysm\w*|\bembol\w*|\bCABG\b|\bstents?\b|\bpacemaker\b|\bspondyl\w*|\bscoliosis\b|\bcardiomegaly\b"
                           r"|\beffusions?\b|\bthicken\w*|\bplaques?\b|\bcalcifi\w*|\bfractur\w*|\bpneumothora\w*|\badenopath\w*|\blymphadenopath\w*|\bLAPs?\b|\bPTX\b"
                           r"|\bL\.?Ns?\b|\blymph\s+nodes?\b|\batheroscler\w*|\bmetasta\w*|\bthymoma\w*|\bstenosis\b|\bnarrow\w*|\w+ectomy\b"
                           r"|\bfatty\b|\bsteatosis\b|\bstitch\w*|\bresect\w*|\bVATS\b"
                           r"|\binfarct\w*|\bPE\b|\brecurren\w*|\bcollaps\w*|\bedema\w*|\bh(?:a)?emorrhag\w*|\babscess\w*|\bdissection\b|\w*hernia\w*"
                           r"|\bthromb\w*|\bh(?:a)?ematoma\w*|\bcancers?\b|\w*carcinoma\w*|\blymphoma\w*|\blipoma\w*|\bextravasation\b|\bdegenerat\w*", _I)
_KEYED = re.compile(r"\s*([^:：]+?)\s*[:：]")
_LEVELS = re.compile(r"\b([CTL])([0-9]{1,2})\s*[,/]\s*([0-9]{1,2})(?=\s*(?:$|[,;./)]|(?:and|old|compression|wedge|burst|fracture\w*|deformit\w*|collapse|vertebr\w*|level\w*)\b))", _I)


_SECTION_NAMES = {LUNGS: "肺", NODES: "縱隔與淋巴結", BONES: "骨頭與胸壁", HEART: "心臟與血管", PLEURA: "肋膜", AIRWAYS: "氣道", ABDOMEN: "上腹部"}
# 幾個發現連在同一行、沒有標點（貼上時換行不見）：大寫開頭的這些字常是下一個發現的開始
_NEXT_FINDING = (r"(?<=[A-Za-z0-9)])\s+(?=(?:No|S/P|Status post|Bilateral|Both|Right|Left|Rt|Lt|Stable|New|Multiple|Mild"
                           r"|Subcentimeter|Small|Calcified|Enlarged|RUL|RML|RLL|LUL|LLL|GG[ON]s?|Consolidation|Emphysema|Bronchiectasis"
                           r"|Thyroid|Hepatic|Liver|Renal|Adrenal|Gallstones?|Splenic|Coronary|Aortic|Cardiomegaly|Pericardial|Pleural"
                           r"|Pneumothorax|Mediastinal|Hilar|Axillary|Rib|Vertebral|Compression\s+fracture|Fracture|Atherosclero\w*|Heart|Cardiac|Trachea|Lungs\s+(?:are\s+)?clear)\b(?!/))")
# 可能是下一個發現開始的地方（留下分隔的文字，不拆時原樣接回去）
_BOUNDARY = re.compile(r"(\s*,?\s+(?:but|however)\s+|\s*,?\s+(?:and|with)\s+|\s*,\s*|\s*&\s*|" + _NEXT_FINDING + ")", _I)
_UNSURE = ",\u00a0"                 # 原文只有空白、看不出否定到哪裡為止：一定要問（印出時 tidy 會變成一般空白）
UNCONFIRMED = "CONFIRM PRESENT OR ABSENT"   # 看不出有還是沒有、醫師還沒回答：報告中明確標出，不印成像是「沒有」的句子
_ADJECTIVE_FIRST = re.compile(r"^\s*(?:(?:no|without|stable|new|multiple|mild|small)\s+)*(?:enlarged|calcified|dilated|thickened)\b", _I)
_LUNG_WORD = re.compile(r"\b(?:lungs?|pulmonary)\b", _I)
_LEVEL = re.compile(r"\b[CTL][0-9]{1,2}\b", _I)
_SIZE = re.compile(r"(?<![0-9.])[0-9]+(?:\.[0-9]+)?\s*(?:mm|cm)\b", _I)
_LARGER = re.compile(r">|\b(?:larger|greater|more|over|above)\b", _I)
_PLACE_WORD = re.compile(r"\b(?:R[UML]L|L[UL]L|lingula\w*|right|left|rt|lt|bil(?:at)?\.?|bilateral|both)(?![A-Za-z])", _I)
_NEW_START = re.compile(r"\s*(?:no|without|s/p|status\s+post|stable|new|bilateral|both|right|left|rt|lt|multiple|RUL|RML|RLL|LUL|LLL)\b", _I)
_NOT_AN_END = re.compile(r"\b(?:in|of|at|to|on|over|and|or|with|post|s/p|status|the|from|near|after|for|both|bilateral|right|left|rt|lt"
                         r"|stable|new|multiple|mild|small|calcified|enlarged|subcentimeter|no)$", _I)


# 停在 nodular（enhancing）：還在形容後面的名詞（nodular enhancing｜pleural thickening），不是一個發現的結尾。
# 後面先寫左右側時，要有 enhancing 才算（Liver surface nodular｜Right pleural effusion 是兩個發現）
_NODULAR_END = re.compile(r"\bnodular(?:\s+(?:and\s+)?(?:enhancing|irregular|smooth|diffuse|circumferential|multifocal|focal))*$", _I)
_NODULAR_NOUN = re.compile(r"\s*(?:pleural|pericardial)\s+(?:thicken|lesion|mass|nodul|metasta|deposit|plaque)\w*", _I)
_SIDE_FIRST = re.compile(r"\s*(?:right|left|rt\.?|lt\.?|bilateral|both)\s+", _I)


# ---------- 結果 ----------

@dataclass(frozen=True)
class Question:
    id: str
    kind: str                                  # choice、multi、date、text
    text: str
    lines: tuple[int, ...] = ()                # 畫面自己用行號顯示醫師寫的那幾行
    choices: tuple[tuple[str, str], ...] = ()
    field: bool = False                        # True：答案是報告欄位（contrast），不影響異常句
    required: bool = False
    value: str | None = None                   # 目前的答案；skip 表示略過
    error: str | None = None
    quick: tuple[str, str] | None = None       # 按一下就送出的組合答案（值, 標籤）；只提供選項，不預先帶入


@dataclass(frozen=True)
class Negative:
    sections: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Interpretation:
    parsed: ParsedKeywords
    contrast: str | None = None                # 醫師寫在輸入中的顯影劑
    negatives: tuple[Negative, ...] = ()
    questions: tuple[Question, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass
class _Piece:
    line: int
    text: str
    lobes: tuple[str, ...] = ()
    section: str | None = None
    side: str | None = None                    # Right／Left／Both
    surgery: bool = False
    raw: bool = False                          # 意思不明：照原文印，不交給 LLM


# ---------- 小工具 ----------

def tidy(text: str) -> str:
    """醫師原文印成一句：去掉頭尾空白與標點、首字大寫、加句點；mediastinum mass 改成形容詞。"""
    text = re.sub(r"\bmediastinum(?=\s+(?:mass|tumou?r|lesion|lymph|LN))", "mediastinal", " ".join(text.split()), flags=_I)
    text = text.strip(" ,.;")
    return f"{text[:1].upper()}{text[1:]}." if text else ""


_FULL_LOBES: dict[str, str] = yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["lobes"]
_ABBREVIATIONS = [
    (re.compile(r"\b(RUL|RML|RLL|LUL|LLL)\b", _I), lambda m: _FULL_LOBES[m.group(1).upper()]),
    (re.compile(r"\bRt\b\.?", _I), lambda m: "right"),
    (re.compile(r"\bbil(?:at)?\b\.?", _I), lambda m: "bilateral"),
    (re.compile(r"\bLt\b\.?", _I), lambda m: "left"),
    (re.compile(r"(?<![A-Za-z/])([RL])(?=\s+[a-z])"), lambda m: "right" if m.group(1) == "R" else "left"),
    (re.compile(r"\bL\.?Ns\b\.?|\bLNs\b", _I), lambda m: "lymph nodes"),
    (re.compile(r"\bLN\b", _I), lambda m: "lymph node"),
    (re.compile(r"\bs/p\b", _I), lambda m: "status post"),
    (re.compile(r"^post\s+(?=(?:right|left|VATS|wedge|lobectomy)\b)", _I), lambda m: "status post "),
]


def _expand(text: str) -> str:
    """固定縮寫展開成全名（RUL、Rt、LNs、S/P）：不靠 LLM，LLM 無法使用時的原文也看得懂。"""
    for pattern, full in _ABBREVIATIONS:
        text = pattern.sub(full, text)
    return text


def _sections(text: str) -> list[str]:
    text, surfaces = _MEDIASTINAL_PLEURA.subn(" ", text)
    return [key for key, pattern in _SECTIONS if pattern.search(text) or surfaces and key == PLEURA]


def _modifies_next(left: str, right: str) -> bool:
    m = _NODULAR_END.search(left)
    if m and "enhancing" in m.group().lower():
        right = _SIDE_FIRST.sub("", right, count=1)
    return bool(m and _NODULAR_NOUN.match(right))


def _wedge(text: str) -> re.Match | None:
    """單寫的 wedge 是肺部楔形切除；同一個子句寫到脊椎、肝腎或甲狀腺（T12 vertebral wedge、liver wedge）就不是。"""
    for m in _BARE_WEDGE.finditer(text):
        start = max((b.end() for b in _WEDGE_BREAK.finditer(text) if b.end() <= m.start()), default=0)
        after = _WEDGE_BREAK.search(text, m.end())
        clause = text[start:after.start() if after else len(text)]
        if not {BONES, ABDOMEN} & set(_sections(clause)) and not _NECK.search(clause):
            return m
    return None


def _is_lung_surgery(text: str) -> bool:
    return bool(_LUNG_SURGERY.search(text) or _wedge(text))


def _is_surgery(text: str) -> bool:
    return bool(_SURGERY.search(text) or _wedge(text))


def _lobes(text: str) -> tuple[str, ...]:
    found = find_lobes(text)
    return tuple(name for name in LOBES.values() if name in found)


def _side(text: str) -> str | None:
    sides = find_sides(text, letters=True)
    if "bilateral" in sides or {"right", "left"} <= sides:
        return "Both"
    return {"right": "Right", "left": "Left"}[sides.pop()] if sides else None


def _located(text: str) -> bool:
    return bool(_sections(text) or _lobes(text) or _side(text) or _NECK.search(text))


def _has_finding(text: str) -> bool:
    """有寫是什麼發現；只有部位（left lung）或開頭的形容詞（Enlarged mediastinal）不算。"""
    return bool(_FINDING_WORD.search(_LUNG_WORD.sub(" ", _ADJECTIVE_FIRST.sub(" ", text))) or _wedge(text))


def _complete(text: str) -> bool:
    return _located(text) and _has_finding(text)


def _split_findings(text: str) -> list[str]:
    """一句拆成幾個發現：「GGO in LUL Bilateral bronchiectasis, No cardiomegaly and Rt rib fracture」→ 四項。
    前後各自是完整的發現才拆；「nodules and bronchiectasis in RUL」「nodules in RUL, RML」不拆。"""
    parts = _BOUNDARY.split(text)
    out, cur, i = [], parts[0], 1
    while i < len(parts):
        sep, nxt, end = parts[i], parts[i + 1], i + 2
        while end < len(parts) and not parts[end].strip() and _needs_more(nxt, parts[end + 1]):    # small｜bilateral｜pleural effusion
            nxt, end = nxt + parts[end] + parts[end + 1], end + 2
        word = sep.strip(" ,").lower()
        if _separate(cur, word or sep.strip(), nxt):
            out.append(cur)
            cur, i = nxt, end
            continue
        own_level = _OWN_LEVEL.search(cur) and re.match(r"fractur|deformit", nxt, _I)    # rib｜fracture 是同一個詞
        if not sep.strip() and not own_level and _NEGATIVE.match(cur) and _complete(cur) and _complete(nxt) and not _NOT_AN_END.search(cur):
            sep = _UNSURE                       # No rib fracture Thyroid nodule：看不出有還是沒有，當成逗號去問
        if not _complete(cur) or not _complete(nxt):
            nxt, end = parts[i + 1], i + 2
        cur, i = cur + sep + nxt, end
    return [p.strip(" ,") for p in [*out, cur] if p.strip(" ,.-")]


def _needs_more(text: str, following: str) -> bool:
    if re.match(r"(?:no|s/p|status\s+post)\b", following, _I) and not re.search(r"\b(?:with|and|or|has|is)$", text, _I):
        return False
    if _NOT_AN_END.search(text):
        return True
    if not _NEGATIVE.match(text) and _negative(text):    # Heart size normal｜RUL nodule
        return False
    if _has_finding(text):                      # GGO｜right lung：後面只是部位
        return not _located(text) and not _has_finding(following)
    return not (_lobes(text) and _complete(following))    # nodule｜right upper lobe｜left rib fracture


def _separate(left: str, sep: str, right: str) -> bool:
    """right 是不是另一個發現。sep 是中間的字：空字串（只有空白）、「,」「&」、and、but。"""
    if _NOT_AN_END.search(left) or not sep and _modifies_next(left, right):
        return False
    if sep == "with":                           # S/P RUL lobectomy with left rib fracture；其他的 with 是在描述同一個發現
        after = _AFTER.search(left)
        return bool(after and (_is_surgery(left[after.end():]) or re.search(r"\w+(?:plasty|ectomy)\b", left[after.end():], _I))
                    and _complete(right) and not _is_surgery(right))
    if _in_differential(left) and not (_NEGATIVE.match(right) or _SIZE.search(right) or _AFTER.match(right) or _lobes(right)):
        return False                            # R/O TB, left pleural effusion or metastasis：都是鑑別診斷
    if not sep and _OWN_LEVEL.search(left) and re.match(r"(?:(?:compression|wedge|burst)\s+)?(?:fracture|deformit)", right, _I):
        return False                            # with T8 fracture、6th rib fracture
    if _TRAILING_NO.fullmatch(left):            # Pleural effusion (-), RUL nodule
        return _complete(right)
    if sep in (",", "and", "&") and _TRAILING_NO.fullmatch(right) and not (_lobes(left) or _SIZE.search(left) or _NEGATIVE.match(left) or _negative(left)):
        return False                            # Pleural effusion and LAP (-)：看不出「沒有」包含幾個，要問
    if not _NEGATIVE.match(right) and _located(left) and (sep == "," or _has_finding(left) or _negative(left)) and _negative(right):    # …, heart size normal
        return True
    if not _NEGATIVE.match(left) and _negative(left) and _complete(right):    # Heart size normal, no rib fracture
        return True
    if not _has_finding(left) or not _has_finding(right):
        return False
    if _NEGATIVE.match(right):                  # RUL nodule, no calcification 是在描述結節，不拆
        return bool(_negated_sections(right) or _sections(right))
    if _NEGATIVE.match(left):
        return _surely_positive(left, sep, right)
    if re.search(r"\binva\w*|\babut\w*|\bextend\w*|\bextension\b|\bretract\w*", right, _I):
        return False
    if _AFTER.match(right) and _is_lung_surgery(right):    # 病灶後面的肺部手術留在同一項，才能問「切除了沒」
        return not _FOCAL.search(left)
    if not sep:
        return _complete(left) and _complete(right)
    r_sec = _sections(right) or _NECK.findall(right)
    if r_sec and not _lobes(right) and _sections(left) != r_sec and _located(left):
        return True
    where, finding = _PLACE_WORD.search(right), _FINDING_WORD.search(right) or _wedge(right)
    if not where:
        return False
    return where.start() < finding.start() or _located(left)   # RUL nodule：部位寫在前面，只修飾自己


_OWN_LEVEL = re.compile(r"(?<!\bof )(?<!\bat )(?:\b[CTL][0-9]{1,2}|\b[0-9]+(?:st|nd|rd|th)(?:\s+ribs?)?|\bribs?)$", _I)


def _in_differential(text: str) -> bool:
    """最後一個 R/O、DDx 還沒結束（分號或大小之後就結束，和 app/keywords.py 相同）。"""
    marks = list(_DIFFERENTIAL.finditer(text))
    return bool(marks) and not re.search(r";", text[marks[-1].end():]) and not _SIZE.search(text[marks[-1].end():])


def _surely_positive(left: str, sep: str, right: str) -> bool:
    """「No A」後面的 B 確定是「有」。不確定時回傳 False，留在同一句由 _negative_scope 問。"""
    if _AFTER.match(right) or re.match(r"\s*stable\b", right, _I) or sep in ("but", "however"):
        return True
    if _SIZE.search(right) and not _LARGER.search(right):
        return True
    if sep == "and" or re.search(r"\bor\b", right, _I) or _PLACE_WORD.search(left):
        return False
    if _LEVEL.match(right.lstrip()):            # T8 compression fracture
        return True
    where = _PLACE_WORD.match(right.lstrip())
    return bool(where) and (not sep or bool(_lobes(where.group())))     # 逗號後面只有左右側時要問


def _surgery_clause(text: str) -> tuple[str, str]:
    """（病灶部分, 手術部分）；「nodules post Rt VATS …」拆在 post 之前。"""
    for m in _AFTER.finditer(text):
        if _is_surgery(text[m.end():]):
            return text[:m.start()].strip(" ,"), text[m.start():].strip(" ,")
    return text, ""


def _negated_sections(text: str) -> list[str]:
    sections, rest = [], text
    for key, pattern in _NEGATED_IN:
        if pattern.search(text if key in (HEART, PLEURA) else rest):
            sections.append(key)
            rest = pattern.sub(" ", rest)
    if _FILLER.sub("", rest) and LUNGS in sections and not re.search(r"\bconsolidat\w*|\blungs?\b|\bpulmonary\b", text, _I) and (_sections(text) or _NECK.search(text)):
        sections.remove(LUNGS)                  # No renal mass、No thyroid nodule 不是肺部
    return sections


def _negative(text: str) -> Negative | None:
    """整句是否定或正常的描述。後面接了肯定的發現（but …）時不算。"""
    if _BUT.search(text):
        return None
    if _NEGATIVE.match(text):
        sections = _negated_sections(text) or _sections(text) or ([LUNGS] if _LUNG.search(text) and not _NECK.search(text) else [])
        return Negative(tuple(dict.fromkeys(sections)), tidy(text))
    if m := _TRAILING_NO.fullmatch(text):
        head = m.group(1)
        if inner := (None if _NEGATIVE.match(head) else _negative(f"No {head}")):
            word = head if re.match(r"[A-Z][A-Z]", head) else head[:1].lower() + head[1:]
            # (-) 與 : no 印成 No …；not seen 是完整的英文，照原文
            return replace(inner, text=tidy(text) if re.search("not|absent", m.group(2), _I) else tidy(f"No {word}"))
    if _NOT_ENLARGED.fullmatch(text):
        return Negative(tuple(_sections(text)[:1]), tidy(text))
    if _NORMAL.search(text) and not _NORMAL_REST.sub("", text):
        sections = _sections(text) or ([LUNGS] if re.search(r"\blungs?\b", text, _I) else [AIRWAYS] if re.search(r"\bairways?\b|\bbronch", text, _I)
                                       else [ABDOMEN] if re.search(r"\babdom\w*|\bpancreas\b", text, _I) else [PLEURA] if re.search(r"\bpleura", text, _I)
                                       else [HEART] if re.search(r"\bvessels?\b", text, _I) else [BONES] if re.search(r"\bthorax\b|\bthoracic\b", text, _I) else [])
        if sections or _NECK.search(text):
            return Negative(tuple(sections[:1]), tidy(text))
    return None


def _sentences(text: str) -> list[str]:
    out, start = [], 0
    for m in _SENTENCE.finditer(text):
        if m.group().startswith(".") and _SHORT_FORM.search(text[start:m.start()]):
            continue
        out.append(text[start:m.start()])
        start = m.end()
    return [*out, text[start:]]


def _segments(text: str) -> list[str]:
    out: list[str] = []
    for sentence in _sentences(text):
        if out and _INTERPRETING.match(sentence) and not _negative(out[-1]):
            out[-1] += f", {sentence.strip()}"
        else:
            out += _split_findings(_without_organ(sentence))
    return out


def _levels(text: str) -> str:
    """T12,11 → T12, T11；分期（T2, 3 nodules）或不相鄰的數字不動。"""
    def expand(m: re.Match) -> str:
        a, b = int(m.group(2)), int(m.group(3))
        return f"{m.group(1)}{a}, {m.group(1)}{b}" if 0 < abs(a - b) <= 3 and 0 < b <= 12 else m.group()
    return text if re.search(r"\bstage|\bTNM\b", text, _I) else _LEVELS.sub(expand, text)


def _without_organ(text: str) -> str:
    """「heart: mild cardiomegaly」去掉 heart:；「bone: metastasis」去掉就不知道部位，所以保留。"""
    m = _KEYED.match(text)
    if m and _ORGAN.fullmatch(m.group(1)):
        rest = text[m.end():].strip()
        if _lobes(rest) or _sections(rest) and (not _sections(m.group(1)) or set(_sections(m.group(1))) & set(_sections(rest))):
            return rest
    return text


@dataclass
class _Extracted:
    """不是發現的部分：可以寫在任何位置，抽出來之後剩下的才拆成發現。"""
    contrast: set[str]
    dates: list[str]
    bad_date: int | None = None                # 寫了 Comparison 但日期看不懂的行號
    rec: str | None = None
    scoped: list[tuple[int, str, str]] = field(default_factory=list)    # 行號, 肺葉（輸入的寫法）, 看不出有還是沒有的內容


def _extract(n: int, text: str, found: _Extracted, keyed: bool = False) -> str:
    if m := _HEADING.match(text):
        text = text[m.end():]
    if m := _COMMAND.match(text):
        text = _WORD_LIMIT.sub(" ", text[m.end():])

    def joiner(m: re.Match) -> str:             # 抽掉之後，前後是不同的發現就用分號隔開
        after = m.string[m.end():].lstrip()
        return "; " if not m.string[:m.start()].strip() or _NEW_START.match(after) or after[:1].isupper() else " "

    def date(m: re.Match) -> str:
        # previous 2020/01/05 RUL lobectomy 是手術日期
        if re.match(r"prior|previous", m.group(), _I) and not re.search(r"\b(?:CT|study|exam|scan)\b", m.group(), _I):
            clause = re.split(r"[,;]", m.string[m.end():])[0]
            if re.search(r"(?:\bs/p|\bstatus\s+post|\bpost|\bop)\s*$", m.string[:m.start()], _I) or _is_surgery(clause):
                return m.group()
        value = _to_date(m.group(1))
        if value is None:
            found.bad_date = found.bad_date or n
        else:
            found.dates.append(value)
        if re.match(rf"{_SIZE.pattern}", m.string[m.end():], _I) and re.search(r"[0-9]\s*(?:mm|cm)\b", m.string[:m.start()], _I):
            return "prev "                      # 8 mm, previous 2023/12/18 5 mm：5 mm 是舊片大小
        return joiner(m)

    text = _CMP.sub(date, text)
    if m := _CMP_KEY.search(text):              # 寫了 Comparison 但沒有看得懂的日期
        rest = text[m.end():]
        if none := _NO_PRIOR.match(rest):
            rest = rest[none.end():]
        else:
            found.bad_date = found.bad_date or n
            if bad := _BAD_DATE.match(rest):
                rest = rest[bad.end():]
        text = f"{text[:m.start()]}; {rest}"
    if found.rec is None and (m := _REC_INSIDE.search(text)):
        found.rec = m.group(1).strip()
        text = f"{text[:m.start()]}{joiner(m)}{text[m.end():]}"
    text = text.strip(" ;,.")
    m = _LEADING_TECHNIQUE.match(text)
    if m and not _describes_lesion(m.group(), keyed or not re.search(r"[,.:;]\s*$", m.group()) and m.end() < len(text)):
        rest = text[m.end():]
        technique = text[:m.end()]
        if not re.match(r"(?:and|or|enhancement)\b", rest, _I) or not (_LUNG.search(rest) or _sections(rest)):
            text = rest
            found.contrast |= _contrast_of(technique if not re.match(r"(?:and|or)\b", rest, _I) else technique + rest)
    # 單獨成一句的檢查方式（RUL nodule. Non-contrast CT）；逗號之間的 contrast enhanced 是在描述病灶
    parts = re.split(r"([;,.]\s+)", text)
    out = parts[0]
    kept = not _technique_part(parts[0], parts[1:2], keyed, len(parts) == 1, found)
    if not kept:
        out = ""
    for i in range(2, len(parts), 2):
        if _technique_part(parts[i], [parts[i - 1], *parts[i + 1:i + 2]], keyed, False, found):
            continue
        out += (parts[i - 1] if out else "") + parts[i]
    return out.strip(" ;,")


def _describes_lesion(text: str, attached: bool) -> bool:
    """contrast enhanced 這類字接在病灶旁邊、沒有寫 CT 時，是在描述病灶。"""
    return attached and not _NO_CONTRAST.search(text) and not re.search(r"CT\b|\bscan\b|\b(?:with|post)[- ]", text, _I) and bool(_CONTRAST.search(text))


def _technique_part(part: str, around: list[str], keyed: bool, alone: bool, found: _Extracted) -> bool:
    if not part.strip(" ;,.") or not _is_technique(part):
        return False
    if _describes_lesion(part, keyed or not alone and any("," in s for s in around)):
        return False
    found.contrast |= _contrast_of(part)
    return True


def _contrast_of(text: str) -> set[str]:
    without = _NO_CONTRAST.search(text)
    return ({"without"} if without else set()) | ({"with"} if _CONTRAST.search(_NO_CONTRAST.sub(" ", text)) else set())


def _is_technique(text: str) -> bool:
    rest = _CONTRAST.sub(" ", _NO_CONTRAST.sub(" ", text))
    return not re.sub(r"\bwithout\b", " ", _CT_WORDS.sub("", rest)).strip() and bool(_contrast_of(text) or re.search(r"\bCT\b", text, _I))


def _to_date(text: str) -> str | None:
    if m := re.search(_MONTH, text, _I):         # Dec 18, 2023／18 Dec 2023／2023 Dec 18
        month = "janfebmaraprmayjunjulaugsepoctnovdec".index(m.group()[:3].lower()) // 3 + 1
        numbers = re.findall(r"[0-9]+", text)
        year = next(x for x in numbers if len(x) == 4)
        return normalize_date(f"{year}/{month}/{next(x for x in numbers if len(x) < 4)}")
    text = re.sub(r"\s*([./\-年月]+)\s*", r"\1", text.strip())
    if re.fullmatch(r"[0-9]{8}", text):
        text = f"{text[:4]}/{text[4:6]}/{text[6:]}"
    return normalize_date(re.sub(r"[年月]", "/", text).rstrip("日 "))


# ---------- 主流程 ----------

def interpret(text: str, answers: dict[str, str] | None = None) -> Interpretation:
    answers = {k: v.strip() for k, v in (answers or {}).items() if v.strip()}
    lines = re.split(r"\r\n|\r|\n", text)
    strict_all = parse_keywords(text)
    if any(re.match(r"\s*格式\s*[:：]", raw) for raw in lines):
        return Interpretation(strict_all)

    notes: list[str] = []
    negatives: list[Negative] = []
    strict_parts: list[tuple[int, str]] = []    # 「名稱: 內容」的部分
    loose: list[tuple[int, str, str]] = []      # 行號, 問題編號用的位置（同一行第幾個）, 內容
    too_long: list[_Piece] = []
    found = _Extracted(set(), [])

    for n, raw in enumerate(lines, 1):
        if n < len(lines) and _WRAPPED_PLEURA.search(raw) and _PLEURA_FIRST.match(lines[n]) and not _negative(lines[n]):
            raw, lines[n] = f"{raw.rstrip()} {lines[n].strip()}", ""    # 下一行留空，後面的行號不變
            notes.append(f"第 {n} 行和第 {n + 1} 行是同一句，已接在一起，請確認")
        if not raw.strip():
            continue
        raw = _BULLET.sub("", raw).translate(_PUNCTUATION)
        if len(raw) > MAX_LINE:
            too_long.append(_Piece(n, " ".join(raw.split()), raw=True))
            notes.append(f"第 {n} 行太長，沒有分析，照原文放在 Others，請分成一行一個發現")
            continue
        fixed = sorted({m.group(1).lower() for m in _TYPO.finditer(raw)})
        if fixed:
            raw = _TYPO.sub(lambda m: _TYPOS[m.group(1).lower()], raw)
            notes.append(f"第 {n} 行：已改正錯字 " + "、".join(f"{w} → {_TYPOS[w]}" for w in fixed))
        if _PIN_TAIL.search(raw):
            notes.append(f"第 {n} 行寫了 pin tail，可能是 pigtail（引流管）的筆誤；系統沒有改字，請確認")
        segments: list[str] = []
        for part in _INNER_KEY.split(" ".join(raw.split())):
            strict_part, rest = _keyed_part(n, part, found)
            if strict_part:
                strict_parts.append((n, strict_part))
            segments += _segments(_levels(rest))
        count = len(segments) + sum(line == n for line, _ in strict_parts)
        if segments and count > 1:
            notes.append(f"第 {n} 行寫了 {count} 個發現，已自動分開，請確認分得對不對")
        loose += [(n, str(n) if i == 1 else f"{n}.{i}", s) for i, s in enumerate(segments, 1)]

    strict = parse_keywords("\n".join(part for _, part in strict_parts))
    if strict.errors:                           # 換回原本的行號
        return Interpretation(replace(strict, errors=tuple(
            _AT_LINE.sub(lambda m: f"第 {strict_parts[int(m.group(1)) - 1][0]} 行", e) for e in strict.errors)))
    cmp_date = found.dates[0] if found.dates else None
    if len(set(found.dates)) > 1:
        notes.append("Comparison：寫了不只一個日期，目前用第一個，請確認")
    if found.rec and strict.rec:
        loose.append((len(lines), f"{len(lines)}.rec", found.rec))
    elif found.rec:
        with_rec = parse_keywords(f"rec: {found.rec}")
        strict = replace(strict, rec=with_rec.rec, rec_months=with_rec.rec_months)

    questions: list[Question] = []
    positives: list[tuple[int, str, str]] = []
    for n, key, segment in loose:
        if re.fullmatch(_DATE, segment.strip(" ,.:"), _I):
            notes.append(f"第 {n} 行有一個日期看不出用途，沒有印出；如果是上一次 CT，請在前面寫 Comparison")
            continue
        if not strict.rec and _REC.match(segment):
            strict = replace(strict, rec=segment)
            continue
        found_negatives, rest = _negative_scope(n, key, segment, answers, questions, notes)
        negatives += found_negatives
        if rest:
            positives.append((n, key, rest))
    for i, (n, lobe_key, segment) in enumerate(found.scoped, 1):      # RUL: No nodule, consolidation
        lobes = " and ".join(_FULL_LOBES[a].lower() for a in _lobes(lobe_key))
        number = sum(line == n for line, _, _ in found.scoped[:i])
        found_negatives, rest = _negative_scope(n, f"{n}.lobe{number}", segment, answers, questions, notes)
        negatives += [y for x in found_negatives for y in _in_lobe(x, lobes)]
        for j, piece in enumerate(_split_findings(rest) if rest else []):
            if _elsewhere_than_lobe(piece):
                positives.append((n, f"{n}.lobe{number}-{j}", piece))
            else:
                strict_parts.append((n, f"{lobe_key}: {piece}"))
    positives.sort(key=lambda p: p[0])
    positives = _join_lines(positives, answers, questions, notes)
    pieces: list[_Piece] = []
    for n, key, segment in positives:
        others = (s for m, k, s in positives if m == n and k != key)
        pieces += _pieces(n, key, segment, answers, questions, notes,
                          only_surgery=not any(_is_surgery(s) for s in others))

    compared = next((n for n, text in sorted([*strict_parts, *((p.line, p.text) for p in pieces)]) if _COMPARISON.search(text)), None)
    if cmp_date is None and (compared or found.bad_date):
        cmp_date = _ask_date(found.bad_date or compared, bool(found.bad_date), answers, questions, notes)
    parsed = _build(strict, strict_parts, [*pieces, *too_long], cmp_date)

    for n, part in strict_parts:                # RUL: mass with mediastinal lymphadenopathy
        m = _KEYED.match(part)
        if m and _lobes(m.group(1)) and (others := [s for s in _sections(part[m.end():]) if s != AIRWAYS]):
            notes.append(_mixed_note(n, [LUNGS, *others], "/".join(_lobes(m.group(1))) + " 下面"))
    contrast = next(iter(found.contrast)) if len(found.contrast) == 1 else None
    order = {"negative": 0, "resected": 0, "join": 1, "cmp_date": 2, "lobe": 3}
    questions.sort(key=lambda q: order[q.id.split(":")[0]])
    return Interpretation(parsed, contrast, tuple(negatives), tuple(questions), tuple(notes))


def _lobe_pieces(key: str, text: str) -> list[tuple[str, str]]:
    """肺葉後面有看不出的寫法時逐句分開：ask 否定句或要問的、own 這個肺葉確定有的、elsewhere 自己寫了其他部位的。"""
    out: list[tuple[str, str]] = []
    for sentence in _sentences(text):
        trailing = _trailing_cut(sentence)
        # nodule and consolidation (-) 要問；mass 3 cm, LAP (-) 的 mass 確定有
        unclear = trailing and "," not in trailing[1].group() and not _SIZE.search(trailing[0][:trailing[1].start()])
        if unclear:
            out.append((sentence.strip(), "ask"))
            continue
        leading = bool(_NEGATIVE.match(sentence))
        pieces = _split_findings(sentence if leading else f"{key} {sentence}")
        for i, piece in enumerate(pieces):
            if not i and not leading:
                out.append((piece[len(key):].strip(" ,;"), "own"))
            elif _NEGATIVE.match(piece):
                out.append((piece, "ask"))
            else:
                out.append((piece, "elsewhere" if _elsewhere_than_lobe(piece) or _negative(piece) else "own"))
    return [(t, kind) for t, kind in out if t]


def _keyed_part(n: int, part: str, found: _Extracted) -> tuple[str | None, str]:
    """（舊寫法「名稱: 內容」的部分, 其餘要拆成發現的文字）"""
    m = _KEYED.match(part)
    if m and _is_keyed(m.group(1), part[m.end():]):
        key, value = m.group(1), part[m.end():].strip()
        if key.lower() == "other":              # 看不出有還是沒有：和直接寫發現一樣處理
            return (None, value) if _unclear_scope(value) else (part, "")
        if key.lower() == "rec":
            return (part, "") if found.rec is None else (None, value)
        value = _extract(n, value, found, keyed=True)
        if not _lobes(key):
            return f"{key}: {value}", ""
        # LUL: GGO 4 mm, stable Bilateral bronchiectasis：後面接的是別的發現。分號後面沒有自己部位的仍屬於這個肺葉
        own, others, scoped = [], [], []
        valid = not parse_keywords(f"{key}: x").errors    # 肺葉打錯時照舊回報錯誤
        for i, chunk in enumerate(re.split(r"\s*;\s*", value)):
            if i and scoped and not own and (_INTERPRETING.match(chunk) or not _has_finding(chunk) and not _located(chunk)):
                scoped[-1] += f", {chunk}"                # 說明接在它描述的發現後面，不單獨成為一個發現
                continue
            if valid and _unclear_scope(chunk) and not (i and _lobes(chunk)):
                for text, kind in _lobe_pieces(key, chunk):
                    {"own": own, "elsewhere": others, "ask": scoped}[kind].append(text)
                continue
            if i and (_INTERPRETING.match(chunk) or not _located(chunk) and not _negative(chunk)):
                own.append(chunk)
                continue
            first, *rest = _split_findings(chunk if i else f"{key} {chunk}") or [""]
            own += [] if i else [first[len(key):].strip(" ,;")]
            others += ([first] if i else []) + rest
        found.scoped += [(n, key, text) for text in scoped]
        if scoped and not any(own):
            return None, "; ".join(others)
        return f"{key}: {'; '.join(c for c in own if c)}", "; ".join(others)
    return None, _extract(n, part, found)


_ORGAN = re.compile(r"(?:lungs?|heart|bones?|pleura|mediastinum|abdomen|liver|airways?|chest\s+wall|thyroid)", _I)


def _is_keyed(name: str, value: str) -> bool:
    """名稱是一個短字（可能是打錯的肺葉縮寫，例如 RUM）時也交給原本的解析回報錯誤，不猜。"""
    key = name.lower().strip()
    if key in ("cmp", "comparison") or _HEADING.fullmatch(f"{name}:") or _NO_CONTRAST.search(key) or key in ("ct", "hrct", "ncct") or _ORGAN.fullmatch(key):
        return False
    if key in ("other", "rec"):
        return True
    tokens = [t for t in re.split(r"[/,+&\s]+|\band\b", key) if t]
    lobes_only = bool(tokens) and all(t in LOBES for t in tokens)
    # LAP: no；RML/RLL: nodule and consolidation (-) 看不出範圍，仍算肺葉
    if key not in LOBES and not (lobes_only and _unclear_scope(value)) and _TRAILING_NO.fullmatch(f"{name}: {value}"):
        return False
    return bool(tokens) and (all(t in LOBES for t in tokens) or not key.isascii() or (len(tokens) == 1 and len(key) <= 4)
                             or any(t in LOBES for t in tokens) and not re.search(r"\s", key))


def _none_of(head: str, tail: str) -> str:
    """「No A」和 B 都沒有：寫成 No A or B（No A, B or C），不留下看不出範圍的逗號。"""
    if re.match(r"[A-Z][a-z]", tail):
        tail = tail[:1].lower() + tail[1:]
    joints = [j for j in re.finditer(r"\s*,?\s+(?:and|or|nor)\s+|\s*[,&]\s*", tail, _I)
              if _has_finding(tail[:j.start()]) and _has_finding(tail[j.end():]) and not _INTERPRETING.match(tail[j.end():])]
    if joints:
        return f"{head}, {tail[:joints[-1].start()]} or {tail[joints[-1].end():]}"
    return f"{head} or {tail}"


def _where(text: str) -> tuple[str, ...]:
    return tuple(_sections(text) or ([LUNGS] if _LUNG.search(text) and not _NECK.search(text) else []))


def _unconfirmed(text: str) -> Negative:
    return Negative(_where(text), f"[{UNCONFIRMED}: {' '.join(text.split()).strip(' ,.;')}]")


def _trailing_cut(segment: str) -> tuple[str, re.Match] | None:
    """「Pleural effusion and LAP (-)」看不出「沒有」包含幾個：（去掉 (-) 的文字, 最後一個發現前面的連接處）。"""
    m = _TRAILING_NO.fullmatch(segment)
    if not m:
        return None
    head = m.group(1)
    joints = list(re.finditer(r"\s*,?\s+and\s+|\s*,\s*|\s*&\s*", head, _I))
    cut = next((j for j in reversed(joints) if _has_finding(head[:j.start()]) and _has_finding(head[j.end():])), None)
    return (head, cut) if cut and not _NEGATIVE.match(head) and not re.search(r"\bor\b", head, _I) else None


def _unclear_scope(text: str) -> bool:
    return any(_doubtful(s) or _trailing_cut(s) for s in (*_sentences(text), *_segments(text)))


def _elsewhere_than_lobe(text: str) -> bool:
    """自己寫了其他部位（left rib fracture、RLL nodule）；氣道可以屬於肺葉（endobronchial lesion）。"""
    return bool(_lobes(text) or _side(text) or _NECK.search(text) or set(_sections(text)) - {LUNGS, AIRWAYS})


def _in_lobe(negative: Negative, lobes: str) -> list[Negative]:
    """肺葉後面的內容寫明是哪一葉；自己寫了其他部位的不加。兩種混在一句時分成兩句，避免變成整個胸部都沒有。"""
    mark = f"[{UNCONFIRMED}: "
    marked = negative.text.startswith(mark)
    text = negative.text[len(mark):-1] if marked else negative.text.rstrip(".")
    no = None if marked else re.match(r"No\s+", text, _I)
    parts = re.split(r"\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+", text[no.end():] if no else text, flags=_I)
    here = [x for x in parts if not _elsewhere_than_lobe(x)]
    if not here:
        return [negative]

    def one(body: str, place: str) -> str:
        return f"{mark}{body}{place}]" if marked else f"{body}{place}."
    place = f" in the {lobes}"
    if len(here) == len(parts) or not (marked or no):
        return [Negative((LUNGS,), one(text, place))]
    there = [x for x in parts if x not in here]

    def joined(items: list[str]) -> str:
        if marked:
            return ", ".join(items)
        return "No " + " or ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)
    return [Negative((LUNGS,), one(joined(here), place)), Negative(_where(" ".join(there)), one(joined(there), ""))]


def _negative_scope(n: int, key: str, segment: str, answers, questions, notes) -> tuple[list[Negative], str]:
    """（否定句, 其餘的發現）。「No A, B」沒有 or／and 時看不出 B 是有還是沒有，要問。"""
    if trailing := _trailing_cut(segment):      # Pleural effusion and LAP (-)
        head, cut = trailing
        if cut:
            q = Question(f"negative:{key}", "choice", "最後寫的「沒有」，是指前面全部，還是只有最後一個？", (n,),
                         (("all", "全部都沒有"), ("last", "只有最後一個沒有，前面的有")))
            value = _answer(questions, q, answers)
            first, own = head[:cut.start()], head[cut.end():]
            last = _negative(segment[cut.end():]) or Negative(_where(own), tidy(f"No {own}"))    # 2 nodules (-)
            if value == "last":
                return [last], first
            if value is None:
                notes.append(f"第 {n} 行最後寫的「沒有」看不出包含幾個發現，報告中以 [{UNCONFIRMED}: …] 標出，請回答上面的問題，或自行修改")
                return [last, _unconfirmed(first)], ""
            word = first if re.match(r"[A-Z][A-Z]", first) else first[:1].lower() + first[1:]
            return [Negative(tuple(_sections(head)) or (LUNGS,), tidy(f"No {word} or {own}"))], ""
    joint = _doubtful(segment)
    if joint:
        head, tail = segment[:joint.start()], segment[joint.end():]
        whole_head, last = head, tail
        plain_or = joint.group().strip(" ,").lower() == "or" and not _SIZE.search(tail)    # No A or left B：英文就是都沒有
        if not re.search(r"\b(?:and|or|nor)\b", head, _I):    # No A, B and C of L1：B 也看不出來，從 A 後面就分開
            early = next((j for j in re.finditer(r"\s*,\s*", head)
                          if _names_something(head[:j.start()]) and _names_something(head[j.end():])), None)
            if early:
                head, tail = segment[:early.start()], segment[early.end():]
        choices = [("all", "都沒有"), ("first", "只有第一個沒有，後面的有")]
        if head != whole_head:
            choices.append(("last", "只有最後一個有，前面的都沒有"))
        q = Question(f"negative:{key}", "choice", "No 後面接的其他發現，也是「沒有」嗎？", (n,), tuple(choices))
        value = _answer(questions, q, answers)
        first = _negative(head) or Negative(_where(head), tidy(head))
        if value == "first":
            return [first], tail.strip()
        if value == "last":
            text = _none_of(head, whole_head[early.end():])
            return [_negative(text) or Negative(_where(text), tidy(text))], last.strip()
        if value is None and plain_or:
            notes.append(f"第 {n} 行 No 後面用 or 接了其他發現，當成都沒有、照原文印出，請確認")
            return [_negative(segment) or Negative(_where(segment), tidy(segment))], ""
        if value is None:
            notes.append(f"第 {n} 行 No 後面接的其他發現，看不出是有還是沒有，報告中以 [{UNCONFIRMED}: …] 標出，請回答上面的問題，或自行修改")
            return [first, _unconfirmed(tail)], ""
        segment = _none_of(head, tail.strip())
    negative = _negative(segment)
    return ([negative], "") if negative else ([], segment)


def _doubtful(segment: str) -> re.Match | None:
    """「No A, B」「No A and left B」的 B 從哪裡開始；看得出都是否定時回傳 None。"""
    if not _NEGATIVE.match(segment):
        return None
    if _UNSURE in segment:
        return re.search(_UNSURE, segment)
    for m in re.finditer(r"\s*,?\s+(?:and|or|with)\s+|\s*,\s*", segment, _I):
        head, tail = segment[:m.start()], segment[m.end():]
        if not _names_something(head) or not _names_something(tail) or _NEGATIVE.match(tail) or _ONLY_COMMENT.fullmatch(tail):
            continue
        if _ONLY_ORGAN.fullmatch(_NEGATIVE.sub("", head, count=1)):    # No liver, bone metastases：liver 不是一個發現
            continue
        # 後面自己寫了部位或大小：很可能是另一個「有」的發現
        word = m.group().strip(" ,").lower()
        if word == "with" and _has_finding(tail) and not _DESCRIBING.match(tail):
            return m
        tail = _DEGREE.sub("", tail)
        if _PLACE_WORD.match(tail) or _LEVEL.match(tail) or _SIZE.search(tail) and not _LARGER.search(segment):
            return m
        if word == "and" and _LEVEL.search(tail) or not word and not re.search(r"\b(?:or|and|nor)\b|/", tail, _I):
            return m
    return None


# 逗號後面只是說明或另一個部位，不是另一個發現：No pleural effusion, unchanged；No metastasis in bone, liver
_COMMENT = r"(?:stable|unchanged|no\s+(?:interval\s+)?change|as\s+before|lungs?|bones?|liver|spleen|adrenals?|kidneys?|brain|pleura|mediastinum|chest\s+wall)"
_ONLY_ORGAN = re.compile(rf"\s*(?:{_COMMENT}|hepatic|renal|splenic|adrenal|osseous|bony)\s*", _I)
_ONLY_COMMENT = re.compile(rf"\s*{_COMMENT}(?:(?:\s*,\s*|\s+)(?:(?:and|or)\s+)?{_COMMENT})*[\s.]*", _I)
_DESCRIBING = re.compile(r"\s*(?:\w+\s+)?(?:calcifi\w*|cavit\w*|enlarg\w*|thicken\w*|fibro\w*)", _I)    # No nodule with calcification
_DEGREE = re.compile(r"^\s*(?:(?:an?|small|tiny|minimal|mild|moderate|severe|large|trace|subtle|few|multiple|new|old|acute|chronic)\s+)*", _I)
# 部位與形容詞；去掉之後還有字，才是有寫是什麼發現
_NOT_A_FINDING = re.compile(_FILLER.pattern + r"|\b(?:R[UML]L|L[UL]L|lingula\w*|right|left|rt|lt|bil(?:at)?|upper|middle|lower|lobes?|hemithorax|fields?|zones?"
                            r"|mediastin(?:al|um)|hilar|axillary|supraclavicular|pleural|pericardial|pulmonary|focal|suspicious|enlarged|other|any|size|is)\b|[^A-Za-z]", _I)


def _names_something(text: str) -> bool:
    return bool(_NOT_A_FINDING.sub("", text))


def _answer(questions: list[Question], q: Question, answers: dict[str, str]) -> str | None:
    """登記問題並回傳有效的答案；沒回答、略過或答案不對時回傳 None。"""
    value = answers.get(q.id)
    valid = {v for v, _ in q.choices}
    if value and value != SKIP and q.kind == "choice" and value not in valid:
        value = None
    if value and value != SKIP and q.kind == "multi":
        value = ",".join(v for v in valid_order(q.choices) if v in value.split(",")) or None
    questions.append(replace(q, value=value))
    return None if value == SKIP else value


def valid_order(choices: tuple[tuple[str, str], ...]) -> list[str]:
    return [v for v, _ in choices]


def _join_lines(items: list[tuple[int, str, str]], answers, questions, notes) -> list[tuple[int, str, str]]:
    out: list[tuple[int, str, str]] = []
    skip_next = False
    for i, (n, key, text) in enumerate(items):
        if skip_next:
            skip_next = False
            continue
        following = items[i + 1] if i + 1 < len(items) else None
        if following and following[0] == n + 1 and _UNFINISHED.search(text) and not _AFTER.match(following[2]):
            q = Question(f"join:{n}", "choice", "這兩行是同一個發現嗎？", (n, n + 1),
                         (("same", "同一個"), ("separate", "分開")))
            value = _answer(questions, q, answers)
            if value == "same":
                out.append((n, key, f"{text.rstrip(' ,')} {following[2]}"))
                skip_next = True
                continue
            if value is None:
                notes.append(f"第 {n} 行和第 {n + 1} 行可能是同一個發現，目前分開寫，請確認")
        out.append((n, key, text))
    return out


def _pieces(n: int, key: str, segment: str, answers, questions, notes, only_surgery: bool = True) -> list[_Piece]:
    """only_surgery：同一行的其他發現沒有另一個手術；有的話手術部位不完整，不拿來當選項。"""
    lesion, surgery = _surgery_clause(segment)
    out: list[_Piece] = []
    parts = _split_findings(lesion) if lesion else []
    if surgery and parts:
        last = parts[-1]
        if _FOCAL.search(last) and not _STILL_THERE.search(last) and not _elsewhere(last, surgery):
            q = Question(f"resected:{key}", "choice", "手術前面寫的病灶，目前仍有，還是已手術切除？", (n,),
                         (("present", "目前仍有"), ("resected", "已手術切除")))
            value = _answer(questions, q, answers)
            if value == "resected":
                parts.pop()
            elif value is None:
                notes.append(f"第 {n} 行同時寫了病灶和手術，看不出病灶是已經開刀切除，還是目前仍有。"
                             "目前照原文印出，請回答上面的問題，或自行修改報告")
                parts.pop()
                # 還不知道病灶在不在：先不問哪一葉
                raw = _place(n, f"{key}-{len(parts)}", last, answers, questions, notes, ask_lobe=False)
                raw.text, raw.raw = f"{last} {surgery}", True
                return [*(_place(n, f"{key}-{i}", p, answers, questions, notes) for i, p in enumerate(parts)), raw]
    # 手術緊接在最後一個發現後面，手術部位只提供給那一個
    out += [_place(n, f"{key}-{i}", p, answers, questions, notes,
                  surgery=surgery if only_surgery and i == len(parts) - 1 else "")
            for i, p in enumerate(parts)]
    if surgery:
        out.append(_place_surgery(n, f"{key}-s", surgery, answers, questions, notes))
    return out


# 明確的部分切除；只寫 resection 可能是整葉切除
_SUBLOBAR = re.compile(r"\bwedge(?:\s+resections?)?\b|\bsegmentectom(?:y|ies)\b|\bsegmental\s+resections?\b", _I)
# 去掉部分切除之後還有別的字（no recurrence in RLL、for RLL cancer、lobectomy），肺葉就不一定都是手術部位
_SURGERY_FILLER = re.compile(r"\b(?:s/p|status|post|after|following|prior|previous|VATS|R[UML]L|L[UL]L|lingula\w*|right|left|rt|lt|upper|middle|lower"
                             r"|lobes?|of|in|the|and|with|on)\b", _I)


def _elsewhere(lesion: str, surgery: str) -> bool:
    """病灶和手術的肺葉都有寫而且不同（LUL nodule s/p RUL lobectomy）：病灶一定還在，不必問。"""
    a, b = set(_lobes(lesion)), set(_lobes(surgery))
    if not a and _is_lung_surgery(surgery) and (_NECK.search(lesion) or set(_sections(lesion)) & {BONES, HEART, ABDOMEN}):
        return True                             # Thyroid nodule s/p RUL lobectomy
    return bool(a and b and not a & b)


def _place_surgery(n: int, key: str, text: str, answers, questions, notes) -> _Piece:
    if not _is_lung_surgery(text) and _sections(text):
        return _place(n, key, text, answers, questions, notes)
    return _Piece(n, text, section=LUNGS, surgery=True)


def _surgery_lobes(surgery: str, side: str) -> tuple[str, ...]:
    """病灶可能還在的手術部位（同一側的肺葉）。整段都看得懂、而且只有一個部分切除才提供；整葉切除後病灶不會還在那裡。"""
    if len(_SUBLOBAR.findall(surgery)) != 1 or re.search(r"[^\W\d_]", _SURGERY_FILLER.sub(" ", _SUBLOBAR.sub(" ", surgery))):
        return ()
    lobes = _lobes(surgery)
    return lobes if all(side_of(a) == side.lower() for a in lobes) else ()


def _place(n: int, key: str, text: str, answers, questions, notes, ask_lobe: bool = True, surgery: str = "") -> _Piece:
    text = text.strip(" ,")
    lobes, sections = _lobes(text), _sections(text)
    if lobes:
        mixed = tuple(s for s in sections if s != AIRWAYS)
        if mixed:
            notes.append(_mixed_note(n, [LUNGS, *mixed], "/".join(lobes) + " 下面"))
        return _Piece(n, text, lobes=lobes)
    if sections:
        if len(sections) > 1:
            notes.append(_mixed_note(n, sections, f"「{_SECTION_NAMES[sections[0]]}」"))
        return _Piece(n, text, section=sections[0])
    if _NECK.search(text):
        return _Piece(n, text)
    side = _side(text)
    if _is_surgery(text) and not _LUNG.search(text):
        return _Piece(n, text, section=LUNGS, surgery=True)
    if _LUNG.search(text):
        if ask_lobe and side in ("Right", "Left"):
            word = "右" if side == "Right" else "左"
            question, quick = f"這個肺部發現只寫了{word}側，在哪一葉？（選填）", None
            if operated := _surgery_lobes(surgery, side):
                question = f"手術部位寫了 {'/'.join(operated)}，但病灶只寫了{word}側。目前的病灶在哪一葉？（選填）"
                quick = (",".join(operated), f"和手術部位相同（{'、'.join(operated)}）")
            choices = tuple((a, a) for a in LOBES.values() if side_of(a) == side.lower())
            value = _answer(questions, Question(f"lobe:{key}", "multi", question, (n,), choices, quick=quick), answers)
            if value:
                return _Piece(n, text, lobes=tuple(value.split(",")))
        return _Piece(n, text, section=LUNGS, side=side)
    notes.append(f"第 {n} 行看不出是哪個部位，已放在 Others，請確認")
    return _Piece(n, text)


def _mixed_note(n: int, sections: list[str], where: str) -> str:
    names = "、".join(_SECTION_NAMES[s] for s in sections)
    return (f"第 {n} 行好像把幾個部位（{names}）的發現寫在一起，目前全部放在{where if where.startswith('「') else ' ' + where}。"
            "如果是不同的發現，請各寫一行，再按「產生草稿」")


def _ask_date(n: int, unreadable: bool, answers, questions, notes) -> str | None:
    value = answers.get("cmp_date")
    date = _to_date(value) if value and value != SKIP and re.fullmatch(_DATE, value) else None
    wrong = value and value != SKIP and not date or unreadable and not value
    questions.append(Question("cmp_date", "date", "Comparison：上一次 CT 是哪一天？（不是這次檢查的日期）", (n,), value=value,
                              error="日期無法辨識，請寫成 YYYY/MM/DD" if wrong else None))
    if date is None:
        notes.append("Comparison：日期無法辨識，報告沒有印 Comparison" if unreadable
                     else "Comparison：寫了和以前比較（例如 Stable），但沒有上一次 CT 的日期")
    return date


def _build(strict: ParsedKeywords, strict_parts: list[tuple[int, str]], pieces: list[_Piece], cmp_date: str | None) -> ParsedKeywords:
    """依行號合併舊寫法與寬鬆寫法；同樣肺葉的寬鬆行合成一段，手術與縫線合成一項。"""
    findings: list[tuple[int, LobeFinding]] = []
    others: list[tuple[int, str, Place | None]] = []
    for n, part in strict_parts:
        one = parse_keywords(part)
        findings += [(n, f) for f in one.findings]
        others += [(n, o, None) for o in one.other]
    by_lobes: dict[tuple[str, ...], tuple[int, list[str]]] = {}
    surgery: tuple[int, list[str]] | None = None
    for p in pieces:
        if p.lobes and not p.raw:
            by_lobes.setdefault(p.lobes, (p.line, []))[1].append(p.text)   # 句型比對後才展開縮寫
        elif p.surgery:
            surgery = surgery or (p.line, [])
            surgery[1].append(_expand(p.text))
        else:
            title = f"{p.side} Lung{'s' if p.side == 'Both' else ''}" if p.side else None
            if p.lobes:                                   # 照原文印的那一項：肺葉寫在原文裡，不另外加標題
                p.section = LUNGS
            text = p.text if p.raw else _expand(p.text)
            others.append((p.line, text, Place(p.section, title, (text,), p.raw)))
    if surgery:
        others.append((surgery[0], "; ".join(surgery[1]), Place(LUNGS, None, tuple(surgery[1]))))
    for lobes, (n, texts) in by_lobes.items():
        items = _phrase_items(texts[0]) if len(texts) == 1 else tuple(_expand(t.strip(" ,.")) for t in texts)
        sizes, prev = sizes_of(items)
        findings.append((n, LobeFinding(lobes, items, sizes, prev)))
    findings.sort(key=lambda x: x[0])
    others.sort(key=lambda x: x[0])
    return replace(strict, format=UNIFIED, cmp_date=cmp_date, findings=tuple(f for _, f in findings),
                   other=tuple(t for _, t, _ in others), places=tuple(p for _, _, p in others),
                   finding_lines=tuple(n for n, _ in findings), other_lines=tuple(n for n, _, _ in others))


def _phrase_items(text: str) -> tuple[str, ...]:
    """「Stable GGO 4 mm in LUL」改成「GGO 4 mm, stable」的寫法，讓常見句型（醫師原文）能套用；其他照原文一項。"""
    if re.search(r"\bstable\b", text, _I):
        rest = re.sub(r"\bstable\b|\b(?:in|at|of|over)\s+(?:the\s+)?(?=(?:R[UML]L|L[UL]L)\b)|\b(?:R[UML]L|L[UL]L)\b|\bnoted\b", " ", text, flags=_I)
        rest = " ".join(rest.split()).strip(" ,.")
        if is_phrase_item(rest):
            return rest, "stable"
    return (_expand(text.strip(" ,.")),)
