"""前端用的 API：勾選表選項、產生、解析原勾選表、修訂分期；自由文字報告（F1 格式與正常段落、關鍵字解析、
異常句與 Impression）。

不保存輸入與輸出，也不寫入 log（spec「資料儲存」「Log」）。
錯誤回應只寫類別，不回填輸入內容：FastAPI 預設的 422 會附上輸入值，這裡改寫。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.checks import MAX_CHARS, char_count
from app.compose import ComposeRequest, compose, options as report_screen_options, questions
from app.formats import MAX_ITEMS, Key, ReportInput, Text, render
from app.keywords import parse_keywords
from app.loose import interpret
from app.prefill import Review, prefill
from app.llm import DEFAULT_QUEUE_TIMEOUT, LLMClient, MisconfiguredClient
from app.report_checks import check_report
from app.lung_form import OPTIONS, TEMPLATE_LINES, UNCHECKED, FormResult, LungForm, generate, t_by_size
from app.revision import parse_form, revise
from app.drafts import NOT_FOUND, QUEUE_FULL, DraftQueue, queue_settings
from app.sentences import LLM_NOT_CONFIGURED, SentenceResult, assemble, plan_sentences

logger = logging.getLogger(__name__)

MAX_PASTE = 100_000  # 貼上內容上限（一份報告上限 4000 字，留足餘裕）
NO_STORE = {"Cache-Control": "no-store"}  # 草稿含病人資料，不讓瀏覽器或中間設備快取


def _no_store(response: Response) -> None:
    response.headers.update(NO_STORE)


router = APIRouter(prefix="/api", dependencies=[Depends(_no_store)])


# ---------- 選項（畫面文字取自模板原文） ----------

_HEADING = re.compile(r"\s*((T[1-4]|M1):.*)")


def _options() -> list[dict]:
    """依模板順序列出每個方框：欄位、值、模板上的文字（換行接續的部分合成一行）、所屬標題（T1:、M1: 等）。"""
    out, group, opts = [], None, iter(OPTIONS)
    for n, line in enumerate(TEMPLATE_LINES):
        if re.match(r"\d\. ", line):
            group = None
        heading = _HEADING.fullmatch(line.rstrip())
        if heading and UNCHECKED not in line:
            group = heading.group(1)
            continue
        parts = line.split(UNCHECKED)[1:]
        for k, part in enumerate(parts):
            label = part.rstrip()
            if k == len(parts) - 1:  # 行內最後一個選項：接上下一行開頭是小寫或「(」的接續文字
                for nxt in TEMPLATE_LINES[n + 1:]:
                    if UNCHECKED in nxt or not re.match(r"\s+[a-z(]", nxt):
                        break
                    label += " " + nxt.strip()
            field, value, _ = next(opts)
            out.append({"field": field, "value": value, "label": label, "group": group})
    return out


OPTION_LIST = _options()


@router.get("/lung-form/options")
def options() -> list[dict]:
    return OPTION_LIST


# ---------- 產生、解析、修訂 ----------

class ParseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=MAX_PASTE)


class DraftRequest(ParseRequest):
    """answers：補充問題的答案；fields：已選的顯影劑、檢查目的等（只用來決定還要問什麼）。"""
    text: Text   # 比貼上報告的上限短：在 event loop 上解析，不可太久
    answers: dict[Key, Text] = Field(default={}, max_length=MAX_ITEMS)
    fields: dict[Key, Text] = Field(default={}, max_length=MAX_ITEMS)
    replaces: str | None = Field(default=None, max_length=64)   # 被這份取代、還沒完成的工作編號：取消，不佔用佇列


class ReviseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    original_text: str = Field(max_length=MAX_PASTE)
    revised: LungForm
    conf_date: str = Field(max_length=20)


def _result(result: FormResult, form: LungForm, extra_warnings: tuple[str, ...] = (), chars_before: int = 0) -> dict:
    # chars：貼回報告後的字數；修訂分期含原勾選表前面的報告文字（與 4000 字提醒的算法相同）
    chars = chars_before + char_count(result.text) if result.text else 0
    return {
        "text": result.text,
        "errors": list(result.errors),
        "warnings": list(result.warnings) + list(extra_warnings),
        "chars": chars,
        "max_chars": MAX_CHARS,
        "suggested_t": t_by_size(form.size_cm) if form.size == "measurable" and form.size_cm else None,
    }


@router.post("/lung-form")
def lung_form(form: LungForm) -> dict:
    result = generate(form)
    over = (f"勾選表超過 {MAX_CHARS} 字",) if result.text and char_count(result.text) > MAX_CHARS else ()
    return _result(result, form, over)


@router.post("/lung-form/parse")
def parse(request: ParseRequest) -> dict:
    parsed = parse_form(request.text)
    form = parsed.form.model_dump(mode="json") if parsed.form else None
    if form:
        for field in ("modality", "location", "t", "n", "m"):
            form[field] = sorted(form[field], key=[v for _, v, _ in OPTIONS].index)
    return {"form": form, "errors": list(parsed.errors)}


class PrefillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Text
    answers: dict[Key, Text] = Field(default={}, max_length=MAX_ITEMS)
    reviews: dict[Key, Review] = Field(default={}, max_length=MAX_ITEMS)   # 醫師對看不懂的發現的確認


@router.post("/lung-form/prefill")
def lung_form_prefill(request: PrefillRequest) -> dict:
    """F9：由輸入的發現預先勾選；看不出來的欄位留空，notes 說明原因。"""
    result = prefill(request.text, request.answers, request.reviews)
    logger.info("lung_form_prefill errors=%d filled=%d blank=%d unclear=%d", len(result.errors),
                sum(n.filled for n in result.notes), sum(not n.filled for n in result.notes), len(result.unclear))
    return {"form": result.form, "notes": [asdict(n) for n in result.notes],
            "unclear": [asdict(u) for u in result.unclear], "errors": list(result.errors)}


@router.post("/lung-form/revise")
def lung_form_revise(request: ReviseRequest) -> dict:
    result = revise(request.original_text, request.revised, request.conf_date)
    return _result(result, request.revised, chars_before=result.chars_before)


# ---------- 自由文字報告 ----------

@router.post("/report")
def report(data: ReportInput) -> dict:
    result = render(data)
    logger.info("report format=%s ok=%s errors=%d warnings=%d",
                data.format, result.text is not None, len(result.errors), len(result.warnings))
    return {
        "text": result.text,
        "errors": list(result.errors),
        "warnings": list(result.warnings),
        "chars": char_count(result.text) if result.text else 0,
        "max_chars": MAX_CHARS,
    }


@router.get("/report/options")
def report_options() -> dict:
    """自由文字報告畫面用：格式名稱、要另外填的欄位、範例、常見句型寫法、肺葉縮寫。"""
    return report_screen_options()


@router.post("/report/compose")
def report_compose(request: ComposeRequest) -> dict:
    """關鍵字＋草稿結果 → 完整自由文字報告（段落位置、Recommendation 都由規則決定）。"""
    result = compose(request)
    logger.info("report_compose ok=%s paragraphs=%d lung_form=%s errors=%d warnings=%d",
                result.text is not None, len(request.paragraphs), request.lung_form is not None,
                len(result.errors), len(result.warnings))
    return {
        "text": result.text,
        "errors": list(result.errors),
        "warnings": list(result.warnings),
        "chars": char_count(result.text) if result.text else 0,
        "max_chars": MAX_CHARS,
    }


@router.post("/report/check")
def report_check(request: ParseRequest) -> dict:
    """F6 一致性、F7 拼字與日期、F8 字數：只提醒，不改寫。"""
    issues = check_report(request.text)
    counts = {k: sum(i.kind == k for i in issues) for k in ("consistency", "form", "spelling", "date", "length")}
    logger.info("report_check %s", " ".join(f"{k}={v}" for k, v in counts.items()))
    return {"issues": [asdict(i) for i in issues]}


@router.post("/keywords/parse")
def keywords_parse(request: ParseRequest) -> dict:
    return asdict(parse_keywords(request.text))


# 整個行程共用一個 LLMClient，同時生成數的限制才有效（app/llm.py）
_llm: LLMClient | MisconfiguredClient | None = None


async def get_llm() -> LLMClient | MisconfiguredClient | None:
    """沒設定 OLLAMA_MODEL 回傳 None（LLM 未設定）；其他設定有誤時記 log 並回傳 MisconfiguredClient。
    兩種情況異常句都改放關鍵字原文，規則部分照常。async：在 event loop 上執行，不會同時建立兩個實例。"""
    global _llm
    if _llm is None:
        if not os.environ.get("OLLAMA_MODEL"):
            return None
        try:
            _llm = LLMClient()
        except ValueError as exc:
            # 訊息只寫環境變數名稱與規則，不含設定值
            logger.error("LLM 設定有誤：%s", exc)
            _llm = MisconfiguredClient()
    return _llm


_drafts: DraftQueue | None = None
_drafts_loop = None


async def get_drafts(llm=Depends(get_llm)) -> DraftQueue | None:
    """LLM 未設定時回傳 None。佇列綁定目前的 event loop（測試每個 TestClient 換新的 loop 時重建）。"""
    global _drafts, _drafts_loop
    if llm is None:
        return None
    loop = asyncio.get_running_loop()
    if _drafts is None or _drafts_loop is not loop or _drafts.client is not llm:
        if _drafts is not None and _drafts_loop is loop:
            _drafts.close()                  # 同一個 loop 上換 client：舊工作取消，避免超過同時生成數
        max_wait, max_queued = queue_settings()
        _drafts = DraftQueue(llm, getattr(llm, "max_concurrent", 1), max_wait, max_queued)
        _drafts_loop = loop
    return _drafts


def current_drafts() -> DraftQueue | None:
    """背景清理用：目前 event loop 上的佇列。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return _drafts if _drafts_loop is loop else None


async def _sentences_via_queue(parsed, drafts: DraftQueue | None) -> SentenceResult:
    """同步版也走草稿佇列，兩條路共用同一個先到先處理的順序與同時生成數。"""
    plan = plan_sentences(parsed)
    if plan.prompt is None:
        return assemble(plan, None, plan.warnings)
    if drafts is None:
        return assemble(plan, None, [*plan.warnings, LLM_NOT_CONFIGURED])
    # 同步呼叫的排隊上限沿用 LLM_QUEUE_TIMEOUT（預設 30 秒），不等到 DRAFT_MAX_WAIT
    job = drafts.submit(plan, wait=True, max_wait=getattr(drafts.client, "queue_timeout", DEFAULT_QUEUE_TIMEOUT))
    if job is None:
        return assemble(plan, None, [*plan.warnings, QUEUE_FULL])
    try:
        await job.waiter
        if job.result is None:
            raise RuntimeError("草稿組合失敗")   # 由 middleware 回固定的錯誤訊息
        return job.result
    finally:
        drafts.discard(job)


@router.post("/sentences")
async def sentences(request: ParseRequest,
                    drafts: DraftQueue | None = Depends(get_drafts)) -> dict:
    """關鍵字 → 常見句型＋LLM 寫的異常段落與 Impression，每句附逐句比對的標示（只提醒、不擋）。"""
    parsed = parse_keywords(request.text)
    if parsed.errors:
        return {"errors": list(parsed.errors), "paragraphs": [], "impression": [], "recommendation": None,
                "warnings": []}
    result = await _sentences_via_queue(parsed, drafts)
    sources = [p.source for p in result.paragraphs]
    flagged = sum(bool(s.issues) for p in result.paragraphs for s in p.sentences)
    flagged += sum(bool(i.issues) for i in result.impression)
    logger.info("sentences format=%s phrase=%d llm=%d keywords=%d flagged=%d warnings=%d",
                parsed.format, sources.count("phrase"), sources.count("llm"), sources.count("keywords"),
                flagged, len(result.warnings))
    return {"errors": [], **_sentence_json(result)}


def _sentence_json(result: SentenceResult) -> dict:
    return {
        "paragraphs": [
            # group 直接帶入 /api/report 的 paragraphs，決定段落放在 Findings 的哪一類
            {"kind": p.kind, "group": "lung" if p.kind == "lobe" else "other",
             "index": p.index, "title": p.title, "source": p.source, "section": p.section,
             "sentences": [{"text": s.text, "issues": list(s.issues)} for s in p.sentences]}
            for p in result.paragraphs
        ],
        "impression": [{"text": i.text, "source": i.source, "issues": list(i.issues)} for i in result.impression],
        "recommendation": result.recommendation,
        "warnings": list(result.warnings),
    }


# ---------- #16 非同步產生：排隊與查詢 ----------

@router.post("/drafts")
async def create_draft(request: DraftRequest, drafts: DraftQueue | None = Depends(get_drafts)) -> dict:
    """先回規則部分（常見句型；交給 LLM 的段落暫放關鍵字原文，source 為 pending）與工作編號。
    不需要 LLM、LLM 未設定或排隊已滿時 id 為 null、status 為 done，result 即最後結果。"""
    if drafts is not None and request.replaces:
        drafts.cancel(request.replaces)
    interp = interpret(request.text, request.answers)
    parsed = interp.parsed
    if parsed.errors:
        return {"errors": list(parsed.errors), "id": None, "status": None, "ahead": None, "result": None,
                "questions": []}
    asked = questions(interp, request.fields)
    plan = plan_sentences(parsed)
    job = None
    if plan.prompt is None:
        result = assemble(plan, None, plan.warnings)
    elif drafts is None:
        result = assemble(plan, None, [*plan.warnings, LLM_NOT_CONFIGURED])
    else:
        job = drafts.submit(plan)
        if job is None:
            result = assemble(plan, None, [*plan.warnings, QUEUE_FULL])
        else:
            result = assemble(plan, None, plan.warnings, pending=True)
    logger.info("drafts format=%s units=%d questions=%d queued=%s", parsed.format, len(plan.units), len(asked),
                job is not None)
    if job is None:
        return {"errors": [], "id": None, "status": "done", "ahead": None, "result": _sentence_json(result),
                "questions": asked}
    view = drafts.view(job.id)
    return {"errors": [], "id": job.id, "status": view["status"], "ahead": view["ahead"],
            "result": _sentence_json(result), "questions": asked}


@router.post("/drafts/questions")
def draft_questions(request: DraftRequest) -> dict:
    """只重新列出問題（選了顯影劑、檢查目的時用；不影響異常句，不必重新產生草稿）。"""
    interp = interpret(request.text, request.answers)
    return {"errors": list(interp.parsed.errors), "questions": questions(interp, request.fields)}


@router.get("/drafts/{job_id}")
async def get_draft(job_id: str, drafts: DraftQueue | None = Depends(get_drafts)):
    """queued／running：result 為 null，ahead 是前面還有幾份；done／failed：result 為最後結果。"""
    view = drafts.view(job_id) if drafts is not None and len(job_id) <= 64 else None
    if view is None:
        return JSONResponse(status_code=404, content={"errors": [NOT_FOUND]}, headers=NO_STORE)
    result = view["result"]
    return {"errors": [], "id": view["id"], "status": view["status"], "ahead": view["ahead"],
            "result": _sentence_json(result) if result is not None else None}


# ---------- 輸入驗證錯誤：不回填輸入內容 ----------

_FIELD_LABELS = {
    "imaging_date": "檢查日期", "modality": "Imaging Modality", "location": "Location", "size": "Size",
    "size_cm": "大小", "t": "T", "n": "N", "m": "M",
    "text": "貼上的內容", "original_text": "原勾選表", "conf_date": "討論會日期", "revised": "修訂版勾選",
    "format": "格式",
    "protocol": "Imaging Protocol", "location_other": "Location Other", "other_findings": "Other findings",
}


# LungForm 自訂檢查的固定訊息；其他例外訊息可能含輸入值，不放行
_KNOWN_VALUE_ERRORS = {
    "日期格式應為 YYYY/MM/DD", "日期不存在", "大小只填數字（單位 cm），例如 5.1",
    "勾選 Measurable 時要填大小", "有填大小時要勾選 Measurable",
    "有填 Other 部位時要勾選 Location 的 Other", "Imaging Protocol 不可換行", "Location Other 不可換行",
    "Other findings 不可包含勾選表的分隔線或標題",
}


def _message(error: dict) -> str:
    loc = error.get("loc", ())
    message = _field_message(error)
    # revised 內的欄位錯誤與整體檢查（loc 為 body.revised）都標明是修訂版；只有整個 revised 缺漏時不標
    in_revised = len(loc) > 1 and loc[1] == "revised" and not (len(loc) == 2 and error.get("type") == "missing")
    if len(loc) > 2 and loc[1] == "lung_form":   # 自由文字報告附上的勾選表
        return f"勾選表：{message}"
    return f"修訂版：{message}" if in_revised else message


def _field_message(error: dict) -> str:
    kind = error.get("type", "")
    field = next((_FIELD_LABELS[x] for x in reversed(error.get("loc", ())) if x in _FIELD_LABELS), None)
    if kind == "value_error":
        message = str(error.get("msg", "")).removeprefix("Value error, ")
        if message in _KNOWN_VALUE_ERRORS:
            return message
        return f"{field} 的值無法辨識" if field else "輸入的資料無法辨識"
    if kind == "missing" and field:
        return f"請填{field}"
    if kind == "extra_forbidden":
        return "有無法辨識的欄位"
    if kind == "string_too_long":
        return "貼上的內容太長" if field in ("貼上的內容", "原勾選表") else f"{field or '輸入'}太長"
    if kind == "json_invalid":
        return "送出的資料格式錯誤"
    return f"{field} 的選項無法辨識" if field else "輸入的資料無法辨識"


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    messages = list(dict.fromkeys(_message(e) for e in exc.errors()))
    return JSONResponse(status_code=422, content={"errors": messages}, headers=NO_STORE)
