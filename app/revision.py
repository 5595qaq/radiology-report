"""F11 修訂分期（胸腔聯合討論會後）：修訂版在上、原版在下，標題加註討論會日期。

原勾選結果不存在伺服器：由醫師貼回原勾選表，這裡解析 ■□ 取得（spec「資料保存」）。
解析時逐行與模板比對，方框被刪掉或文字被改動就回報錯誤，不猜。
取消的選項照模板印 □（範例中被直接刪掉方框，是要避免的錯誤）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.checks import MAX_CHARS, char_count

from pydantic import ValidationError

from app.lung_form import (
    BLANK, CHECKED, CRLF, MAX_LINE_TEXT, MAX_OTHER_FINDINGS, OPTIONS, OTHER_INDENT, TEMPLATE_LINES, UNCHECKED,
    FormResult, LungForm,
    fill_template, generate,
)

# 修訂版是否附上重新產生的 IMP 行（spec F11「重新產生 IMP 與總分期」）。
# 範例的修訂版沒有 IMP，待醫師確認（spec 待確認：修訂版是否也要 IMP 行）；定案後只改這裡。
REVISED_INCLUDES_IMP = True

SEP = "= = = = = ="
_TITLE = TEMPLATE_LINES[0]
_OTHER = next(i for i, line in enumerate(TEMPLATE_LINES) if line.startswith("6. Other findings:"))
_SEP = TEMPLATE_LINES.index(SEP)
if TEMPLATE_LINES[_SEP + 1:] != ["IMP:", TEMPLATE_LINES[-1]] or "{tnm}" not in TEMPLATE_LINES[-1]:
    raise RuntimeError("勾選表模板的結尾不是「= = = = = =」「IMP:」與 IMP 句子；模板是否被修改？")
_BLANK_OTHER = TEMPLATE_LINES[_OTHER + 1:_SEP]  # 模板中 Other findings 下的空白行
if any(line.count(BLANK) > 1 or (BLANK in line and "{" in line) for line in TEMPLATE_LINES[:_OTHER + 1]):
    raise RuntimeError("勾選表模板的 ____ 欄位與其他佔位符同一行；模板是否被修改？")

_REVISED_SUFFIX = " ( revised staging after {date} chest conf meeting)"
_REVISED_TITLE_RE = re.compile(re.escape(_TITLE) + r" \( revised staging after .* chest conf meeting\)")
_DATE_RE = re.compile(r"[0-9]{4}/[0-9]{2}/[0-9]{2}")
_PLACEHOLDERS = ("{imaging_date}", "{size_cm}", BLANK)  # BLANK：醫師可填文字的 ____ 欄位



def _line_pattern(line: str) -> tuple[re.Pattern, list[str]]:
    """模板行 → 比對貼上內容的正規式；kinds 依序記錄每個群組是 □ 或哪個佔位符。"""
    kinds, regex = [], ""
    for part in re.split("(" + "|".join(map(re.escape, _PLACEHOLDERS)) + ")", line.rstrip()):
        if part in _PLACEHOLDERS:
            kinds.append(part)
            regex += r"(.*?)" if part == BLANK else r"(\S*)"
            continue
        for ch in part:
            if ch == UNCHECKED:
                kinds.append(UNCHECKED)
                regex += f"([{CHECKED}{UNCHECKED}])"
            else:
                regex += re.escape(ch)
    return re.compile(regex), kinds


_PATTERNS = [_line_pattern(line) for line in TEMPLATE_LINES[1:_OTHER + 1]]


@dataclass(frozen=True)
class ParsedForm:
    """成功時 form、imp 有值、errors 為空；失敗時 form 為 None。"""
    form: LungForm | None
    imp: str | None = None                      # 原 IMP（IMP: 之後各行，CRLF 連接），照原樣保留
    other_findings: tuple[str, ...] = ()        # 「6. Other findings:」下的各行，照原樣保留
    blanks: tuple[str, ...] = ()                # 醫師在 ____ 欄位（Imaging Protocol、Other）填的文字
    chars_before: int = 0                       # 勾選表前面的報告文字字數（只用於 4000 字提醒）
    errors: tuple[str, ...] = ()


def _fail(message: str) -> ParsedForm:
    return ParsedForm(form=None, errors=(message,))


def parse_form(text: str) -> ParsedForm:
    """從醫師貼回的文字解析勾選表。勾選表前面可以有自由文字報告。錯誤訊息不回填貼上的內容。

    比對模板時忽略行尾空白（貼上時可能被去掉）；醫師寫的文字（____ 欄位、Other findings、IMP）照原樣保留。
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    plain = [i for i, line in enumerate(lines) if line.rstrip() == _TITLE]
    revised = [i for i, line in enumerate(lines) if _REVISED_TITLE_RE.fullmatch(line.rstrip())]
    if revised:
        return _fail("貼上的是修訂版勾選表；再次修訂尚未支援，請貼上原勾選表")
    if len(plain) > 1:
        return _fail("貼上的內容有多份勾選表，請只貼上要修訂的那一份")
    if not plain:
        return _fail("找不到勾選表")
    start = plain[0]

    marks, values, blanks = [], {}, []
    for offset, (pattern, kinds) in enumerate(_PATTERNS, start=1):
        if start + offset >= len(lines):
            return _fail("勾選表不完整")
        match = pattern.fullmatch(lines[start + offset].rstrip())
        if not match:
            return _fail(f"勾選表與模板不符（第 {offset + 1} 行）")
        for kind, value in zip(kinds, match.groups()):
            if kind == UNCHECKED:
                marks.append(value == CHECKED)
            elif kind == BLANK:
                blanks.append(value if value.strip() else BLANK)
            else:
                values[kind] = value

    # 6. Other findings 下到分隔線之間是醫師的文字
    i = start + _OTHER + 1
    other = []
    while i < len(lines) and lines[i].rstrip() != SEP:
        other.append(lines[i])
        i += 1
    if i >= len(lines):
        return _fail("勾選表不完整")
    if not any(line.strip() for line in other):
        other = list(_BLANK_OTHER)

    # IMP: 之後到第一個空行為止；再後面還有文字表示貼錯範圍
    if i + 1 >= len(lines) or lines[i + 1].rstrip() != "IMP:":
        return _fail("勾選表缺少 IMP")
    imp = []
    j = i + 2
    while j < len(lines) and not lines[j].strip():  # IMP: 下先空一行
        j += 1
    while j < len(lines) and lines[j].strip():
        imp.append(lines[j].rstrip())
        j += 1
    if not imp:
        return _fail("勾選表缺少 IMP")
    if any(line.strip() for line in lines[j:]):
        return _fail("勾選表後面還有其他文字，請只貼到 IMP 為止")

    data: dict = {"imaging_date": values["{imaging_date}"]}
    size_cm = values["{size_cm}"]
    if size_cm not in ("", BLANK):
        data["size_cm"] = size_cm
    for (field, value, _), checked in zip(OPTIONS, marks):
        if not checked:
            continue
        if field == "size":
            if "size" in data:
                return _fail("勾選表的內容無法辨識")
            data["size"] = value
        else:
            data.setdefault(field, set()).add(value)
    # 醫師填的文字放進勾選的欄位，讀入後在畫面上可直接修改（原版重印仍用 blanks、other_findings 照原樣）
    if blanks[0] != BLANK:
        data["protocol"] = blanks[0]
    if blanks[1] != BLANK and "Other" in data.get("location", set()):
        data["location_other"] = blanks[1]   # 沒勾 Other 卻有文字：不放進勾選，原版重印仍照原樣
    if other != list(_BLANK_OTHER):
        # 去掉模板的兩格空白（產生時會加回），其餘照寫
        data["other_findings"] = "\n".join(_strip_indent(line) for line in other)
    texts = {k: data.pop(k) for k in ("protocol", "location_other", "other_findings") if k in data}
    try:
        LungForm(**data, **texts)
    except ValidationError:
        try:
            LungForm(**data)
        except ValidationError:
            pass                      # 勾選本身就有問題：下面照原本的錯誤回報
        else:
            return _fail(f"原勾選表手寫的文字太長（Other findings 上限 {MAX_OTHER_FINDINGS} 字、"
                         f"其他欄位 {MAX_LINE_TEXT} 字），請先縮短再貼上")
    data.update(texts)
    try:
        form = LungForm(**data)
    except ValidationError:
        return _fail("勾選表的內容無法辨識")
    return ParsedForm(form=form, imp=CRLF.join(imp), other_findings=tuple(other), blanks=tuple(blanks),
                      chars_before=char_count("".join(line + "\n" for line in lines[:start])))  # 含接到勾選表前的換行


def _strip_indent(line: str) -> str:
    """去掉行首最多兩格空白（模板 Other findings 下那一行的兩格空白）。"""
    return line[min(len(line) - len(line.lstrip(" ")), len(OTHER_INDENT)):]


_TEXT_FIELDS = ("protocol", "location_other", "other_findings")


def _restore(lines: list[str], parsed: ParsedForm) -> list[str]:
    """重印原版：填回醫師在 ____ 欄位與 Other findings 寫的原文（照原樣，不經過勾選欄位的整理）。
    lines 是原版勾選（不含文字欄位）經 fill_template() 的各行。修訂版改由勾選的文字欄位產生，不用這裡。
    """
    blanks = iter(parsed.blanks)
    out = []
    for template, line in zip(TEMPLATE_LINES[:_OTHER + 1], lines):
        if BLANK in template:  # 這些行只有 □（填成 ■ 長度不變），____ 的位置與模板相同
            idx = template.index(BLANK)
            line = line[:idx] + next(blanks) + line[idx + len(BLANK):]
        out.append(line)
    return out + list(parsed.other_findings) + lines[_SEP:]


def revise(original_text: str, revised: LungForm, conf_date: str) -> FormResult:
    """產生修訂分期：修訂版（標題加註討論會日期）在上，原版保留在下。錯誤一次全部列出。

    original_text 是醫師貼回的原勾選表；revised 是在原勾選結果上修改後的勾選；conf_date 是討論會日期 YYYY/MM/DD。
    """
    errors = []
    try:
        if not _DATE_RE.fullmatch(conf_date):
            raise ValueError
        conf = datetime.strptime(conf_date, "%Y/%m/%d")
    except (TypeError, ValueError):
        conf = None
        errors.append("討論會日期格式應為 YYYY/MM/DD")
    if conf is not None and conf < datetime.strptime(revised.imaging_date, "%Y/%m/%d"):
        errors.append("討論會日期早於檢查日期")

    parsed = parse_form(original_text)
    errors += [f"原勾選表：{e}" for e in parsed.errors]
    if parsed.form is not None and parsed.form.imaging_date != revised.imaging_date:
        errors.append("修訂版的檢查日期與原勾選表不同")
    # 修訂版的文字欄位：畫面會送出（讀入原勾選表時已帶入、醫師可修改）；沒送的欄位沿用原版
    if parsed.form is not None:
        carry = {f: getattr(parsed.form, f) for f in _TEXT_FIELDS if f not in revised.model_fields_set}
        if "location_other" in carry and "Other" not in revised.location:
            carry["location_other"] = None   # 修訂版取消 Other：不帶入原部位
        revised = revised.model_copy(update=carry)
    result = generate(revised)
    errors += [f"修訂版：{e}" for e in result.errors]
    warnings = [f"修訂版：{w}" for w in result.warnings]
    if errors:
        return FormResult(text=None, errors=tuple(errors), warnings=tuple(warnings))

    top = result.text.split(CRLF)
    top[0] = _TITLE + _REVISED_SUFFIX.format(date=f"{conf:%m/%d}")
    if not REVISED_INCLUDES_IMP:
        top = top[:top.index(SEP, _OTHER) + 1]
    # 原版照貼回的原文重印：先印沒有文字的模板，再填回原文（不經過勾選欄位的整理）
    bottom = _restore(fill_template(parsed.form.model_copy(update=dict.fromkeys(_TEXT_FIELDS))),
                      parsed)
    bottom = bottom[:bottom.index(SEP, _OTHER) + 1] + ["IMP:", parsed.imp]
    text = CRLF.join(top + [""] + bottom)
    if conf > datetime.now():
        warnings.append("討論會日期晚於今天，請確認年份")  # 標題只印 MM/DD，年份打錯看不出來
    # 醫師把修訂結果貼回報告，取代原勾選表：前面的報告文字也算在同一份報告內
    if parsed.chars_before + char_count(text) > MAX_CHARS:
        warnings.append(f"修訂分期全文（含前面的報告文字）超過 {MAX_CHARS} 字")
    return FormResult(text=text, errors=(), warnings=tuple(warnings), chars_before=parsed.chars_before)
