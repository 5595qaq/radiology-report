// 自由文字報告的畫面：關鍵字 → 產生草稿（/api/drafts，排隊與輪詢）→ 組合完整報告（/api/report/compose）
// → 醫師修改 → 報告檢查（/api/report/check）→ 複製（CRLF）。
// 段落位置、正常句、Recommendation 全部由後端規則決定，這裡只負責畫面。
// 不使用任何瀏覽器儲存（本機儲存、cookie 等）：關鍵字、草稿與報告只放在這個分頁的記憶體，關閉即消失。
// 複製沿用 app.js 的 copyText；附上勾選表時用 app.js 的 readForm() 取勾選結果、mode 判斷是否在修訂分期
// （先載入 app.js）。勾選表由後端依勾選結果產生，不送前端的文字。
"use strict";

(() => {
  const el = (id) => document.getElementById(id);
  const POLL_MS = 1500;
  const SOURCE_LABELS = {
    phrase: "常見句型",
    llm: "LLM",
    keywords: "關鍵字原文（LLM 未使用）",
    pending: "產生中，暫放關鍵字原文",
  };

  let formatFields = {};      // 格式 → [{name, label}]（關鍵字沒有涵蓋、要另外填的欄位）
  let sectionTitles = {};     // 統一格式的段落 key → 標題
  let formatInfo = {};        // 格式 → {id, name, example, phrases}（/api/report/options）
  const FORMAT_LINE = /^[ \t\u3000]*格式[ \t\u3000]*[:：].*$/m;
  const UNIFIED = "U";         // 沒寫「格式:」時的統一格式（後端 app/keywords.py 的 UNIFIED）
  const fieldValues = {};     // 欄位 name → 醫師填的值（換格式時保留）
  let lastKeywords = null;    // 上一份草稿的關鍵字
  const freshFields = new Set();   // 關鍵字改過之後才填的欄位（屬於下一份草稿）
  let copied = false;         // 目前這份已複製：之後填的欄位算下一份
  const carried = new Set();       // 沿用上一份草稿內容、醫師還沒改過的欄位
  const answers = {};         // 補充問題的答案（問題 id → 值；skip 表示略過），每次和關鍵字一起送出
  let questions = [];         // 目前要問的補充問題（後端 app/loose.py 決定）
  let draft = null;           // {keywords, id, status, result}：產生草稿當時的關鍵字與最新結果
  let draftSeq = 0;           // 重新產生或清除時遞增，讓舊的輪詢與組合結果作廢
  let pollTimer = null;
  let composeSeq = 0;
  let composedText = null;    // 最近一次組合的報告（CRLF）
  let pendingText = null;     // 醫師改過報告後才回來的新組合結果，等醫師決定是否取代
  let edited = false;         // 報告框被醫師修改過
  let composeOk = false;      // 最近一次組合沒有錯誤（有錯誤時不能複製，例如勾選表 M1c 未細分）
  let checkTimer = null;
  let fieldTimer = null;
  let statusTimer = null;
  // 自動勾選（F9）：醫師動過的欄位不自動更改；複製後換下一份時全部重新開始
  const FORM_GROUPS = { "imaging-date": "imaging_date", "size-cm": "size", "location-other": "location",
                        protocol: "protocol", "other-findings": "other_findings" };
  const manualGroups = new Set();
  const copiedGroups = new Set();   // 複製前手動改的：下一次「產生草稿」起不再沿用
  const reviews = {};         // 看不懂的發現（id → unrelated／related），由醫師確認，每次一起送出
  let reviewItems = [];       // 伺服器最近一次列出的項目
  let reviewShown = "";       // 目前列出的項目；沒變就不重畫，鍵盤焦點才不會跑掉
  let prefillSeq = 0;
  let prefilling = false;     // 自動勾選的結果回來前不能複製

  // ---------- 共用 ----------

  function showList(id, items) {
    el(id).replaceChildren(...items.map((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      return li;
    }));
  }

  async function request(path, body) {
    const options = body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    };
    try {
      const response = await fetch(path, options);
      const data = await response.json().catch(() => null);
      if (response.status === 404 && path.startsWith("/api/drafts/")) return { notFound: true };
      if (!data || (!response.ok && !data.errors)) {
        return { errors: [`伺服器回應錯誤（${response.status}），請稍後再試`] };
      }
      return data;
    } catch (e) {
      return { errors: ["無法連線到伺服器"] };
    }
  }

  function formatOf(text) {
    // 與後端相同：全形英數與全形空白先轉半形（格式：Ａ → 格式:A），只看同一行
    const half = text.replace(/[\uFF01-\uFF5E]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0xFEE0))
      .replace(/\u3000/g, " ");
    if (!/^[ \t]*格式[ \t]*[:：]/m.test(half)) return UNIFIED;
    const m = half.match(/^[ \t]*格式[ \t]*[:：][ \t]*([A-Ea-e])[ \t]*$/m);
    return m ? m[1].toUpperCase() : null;
  }

  // ---------- 格式欄位 ----------

  function renderFields() {
    const fields = (formatFields[formatOf(el("keywords").value)] || []).filter((f) => !f.asked);
    const box = el("report-fields");
    const current = [...new Set([...box.querySelectorAll("input, textarea")].map((i) => i.name))].join(",");
    if (current === fields.map((f) => f.name).join(",")) return;
    box.replaceChildren(...fields.map((f) => {
      const label = document.createElement("label");
      const input = document.createElement(f.multiline ? "textarea" : "input");
      if (f.multiline) input.rows = 2;
      input.name = f.name;
      input.autocomplete = "off";
      input.value = fieldValues[f.name] || "";
      // 範例與「報告中會寫成」一直看得到（placeholder 一打字就消失）
      const hint = document.createElement("div");
      hint.className = "field-hint";
      if (f.example) {
        input.placeholder = `例：${f.example}`;
        const example = document.createElement("code");
        example.textContent = f.example;
        hint.append("例：", example);
      }
      for (const usage of f.usage) {
        const line = document.createElement("div");
        line.className = "field-usage";
        line.textContent = `報告中：${usage}`;
        hint.appendChild(line);
      }
      label.append(f.label, input, hint);
      return label;
    }));
  }

  // ---------- 補充問題 ----------

  const SKIP = "skip";

  function renderQuestions() {
    const box = el("questions");
    box.hidden = questions.length === 0;
    const title = document.createElement("strong");
    title.textContent = keywordsChanged() ? "輸入已修改，請重新產生草稿後再回答" : "請補充（可以略過；答完會自動更新草稿）";
    box.replaceChildren(title, ...questions.map(renderQuestion));
  }

  function renderQuestion(q) {
    const set = document.createElement("fieldset");
    set.disabled = keywordsChanged();
    if (q.value !== null && !q.error) set.className = "answered";
    const legend = document.createElement("legend");
    legend.textContent = q.text;
    set.appendChild(legend);
    if (q.lines.length && draft) {          // 直接顯示醫師寫的那幾行
      const source = document.createElement("code");
      const lines = draft.keywords.split(/\r\n|\r|\n/);
      source.textContent = q.lines.map((n) => lines[n - 1]).join("\n");
      set.appendChild(source);
    }
    const chosen = (q.value || "").split(",");
    const option = (type, value, text, checked) => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = type;
      input.name = `q-${q.id}`;
      input.value = value;
      input.checked = checked;
      label.append(input, ` ${text}`);
      return { label, input };
    };
    if (q.kind === "choice") {
      for (const c of q.choices) {
        const { label, input } = option("radio", c.value, c.label, q.value === c.value);
        input.addEventListener("change", () => answer(q, c.value));
        set.appendChild(label);
      }
    } else {
      let read;
      if (q.quick) {                        // 例如「和手術部位相同（RUL、RML）」：按一下就送出
        const quick = document.createElement("button");
        quick.type = "button";
        quick.textContent = q.quick[1];
        quick.addEventListener("click", () => answer(q, q.quick[0]));
        set.append(quick, " ");
      }
      if (q.kind === "multi") {
        const boxes = q.choices.map((c) => option("checkbox", c.value, c.label, chosen.includes(c.value)));
        set.append(...boxes.map((b) => b.label));
        read = () => boxes.filter((b) => b.input.checked).map((b) => b.input.value).join(",");
      } else {
        const input = document.createElement("input");
        input.name = `q-${q.id}`;
        input.autocomplete = "off";
        input.placeholder = q.kind === "date" ? "YYYY/MM/DD" : "";
        input.value = q.value && q.value !== SKIP ? q.value : "";
        input.addEventListener("keydown", (event) => {
          if (event.key === "Enter" && !event.ctrlKey && !event.metaKey && input.value.trim()) answer(q, input.value.trim());
        });
        set.appendChild(input);
        read = () => input.value.trim();
      }
      const confirm = document.createElement("button");
      confirm.type = "button";
      confirm.textContent = "確定";
      confirm.addEventListener("click", () => { if (read()) answer(q, read()); });
      set.appendChild(confirm);
    }
    if (!q.required) {
      const { label, input } = option("radio", SKIP, "略過", q.value === SKIP);
      input.addEventListener("change", () => answer(q, SKIP));
      set.appendChild(label);
    }
    if (q.error) {
      const error = document.createElement("div");
      error.className = "error";
      error.textContent = q.error;
      set.appendChild(error);
    }
    return set;
  }

  async function answer(q, value) {
    if (!draft || keywordsChanged()) return;
    if (q.field) {                          // 顯影劑：只重新組合報告
      fieldValues[q.id] = value;
      composeOk = false;                    // 新結果回來前不能複製舊的內容
      updateCopy();
      compose();
      const seq = draftSeq;
      const data = await request("/api/drafts/questions", draftBody(draft.keywords));
      if (seq !== draftSeq || !data.questions) return;
      questions = data.questions;
      renderQuestions();
      return;
    }
    if (edited && !window.confirm("報告已修改過，回答後會重新產生並取代目前的報告，確定嗎？")) {
      renderQuestions();
      return;
    }
    edited = false;
    answers[q.id] = value;
    generate(true);
  }

  function draftBody(keywords) {
    return { text: keywords, answers, fields: currentFields(formatOf(keywords)) };
  }

  // 換下一份時清掉答案與顯影劑，重新提問，避免用到上一位病人的
  function forgetAnswers() {
    for (const id of Object.keys(answers)) delete answers[id];
    for (const f of Object.values(formatFields).flat()) if (f.asked) delete fieldValues[f.name];
    questions = [];
    forgetReviews();
  }

  function forgetReviews() {
    for (const id of Object.keys(reviews)) delete reviews[id];
    showReview([]);
  }

  function isNextReport(keywords) {
    return keywords !== lastKeywords || !keywords.trim() || copied;
  }

  // ---------- 格式選擇與關鍵字寫法 ----------

  function renderOptions(options) {
    sectionTitles = options.sections;
    formatInfo = {};
    formatFields = {};
    for (const f of options.formats) {
      formatInfo[f.id] = f;
      formatFields[f.id] = f.fields;
    }
    el("lobe-list").textContent = options.lobes.map((l) => `${l.abbr}（${l.name}）`).join("、");
  }

  function syncHelp() {
    // 句型說明依格式不同（醫師直接打「格式: C」仍可用舊格式）
    const format = formatOf(el("keywords").value);
    const info = formatInfo[format];
    const phrases = info ? info.phrases : [];
    el("phrase-help").hidden = phrases.length === 0;
    el("phrase-list").replaceChildren(...phrases.map((p) => {
      const li = document.createElement("li");
      const code = document.createElement("code");
      code.textContent = p;
      li.appendChild(code);
      return li;
    }));
  }

  function insertExample() {
    const format = formatOf(el("keywords").value) || UNIFIED;
    const info = formatInfo[format];
    if (!info) return;
    const rest = el("keywords").value.replace(FORMAT_LINE, "").trim();
    if (rest && !window.confirm("以範例取代目前的關鍵字嗎？")) return;
    el("keywords").value = format === UNIFIED ? info.example : `格式: ${format}\n${info.example}`;
    onKeywordsInput();
  }

  function onKeywordsInput() {
    if (checklistKeywords !== null && checklistKeywords !== el("keywords").value) {
      checklistKeywords = null;
      ++prefillSeq;
      prefilling = false;
      forgetReviews();
      if (mode !== "revise") {
        const current = readForm();
        const keep = {};
        for (const group of manualGroups) keep[group] = current[group];
        if (manualGroups.has("size")) keep.size_cm = current.size_cm;
        if (manualGroups.has("location")) keep.location_other = current.location_other;
        fillForm(keep);
        schedule();
      }
      showNotes([{ text: "輸入已修改，請重新產生勾選表", filled: false }]);
    }
    renderFields();
    syncHelp();
    updateCopy();
    if (keywordsChanged()) setStatus("輸入已修改，請重新產生草稿");
    renderQuestions();
  }

  function currentFields(format) {
    const out = {};
    for (const f of formatFields[format] || []) {
      const value = (fieldValues[f.name] || "").trim();
      if (value) out[f.name] = value;
    }
    return out;
  }

  // 換下一份時，標出沿用上一份內容的欄位（可能是上一位病人的病史）。
  // 全部正常的報告關鍵字都是空的，看不出換了病人，所以空的或已複製過也算換下一份
  function markCarried(keywords) {
    if (lastKeywords !== null && isNextReport(keywords)) {
      for (const name of Object.keys(fieldValues)) if (!freshFields.has(name)) carried.add(name);
    }
    freshFields.clear();
    copied = false;
    lastKeywords = keywords;
  }

  function carriedWarnings(format) {
    const filled = currentFields(format);
    return (formatFields[format] || []).filter((f) => carried.has(f.name) && f.name in filled)
      .map((f) => `「${f.label}」沿用上一份草稿填的內容，請確認是同一位病人`);
  }

  // ---------- 草稿 ----------

  function setStatus(text) {
    el("draft-status").textContent = text;
  }

  function statusText(data) {
    if (data.status === "queued") return `排隊中，前面還有 ${data.ahead} 份`;
    if (data.status === "running") return "LLM 產生中…";
    if (data.status === "failed") return "LLM 未完成，異常句暫放關鍵字原文";
    return "草稿完成";
  }

  function finished() {
    return Boolean(draft && draft.result && !draft.lost
      && (draft.id === null || draft.status === "done" || draft.status === "failed"));
  }

  function renderDraft() {
    const view = el("draft-view");
    if (!draft || !draft.result) {
      view.replaceChildren();
      showList("draft-warnings", []);
      return;
    }
    const nodes = [];
    const sentence = (text, issues) => {
      const p = document.createElement("p");
      p.textContent = text;
      const out = [p];
      if (issues.length) {
        p.className = "flagged";
        const ul = document.createElement("ul");
        ul.className = "issues";
        ul.replaceChildren(...issues.map((i) => {
          const li = document.createElement("li");
          li.textContent = i;
          return li;
        }));
        out.push(ul);
      }
      return out;
    };
    const heading = (title, source) => {
      const h = document.createElement("h3");
      h.textContent = title;
      if (source) {
        const span = document.createElement("span");
        span.className = "source";
        span.textContent = `（${SOURCE_LABELS[source] || source}）`;
        h.appendChild(span);
      }
      return h;
    };
    for (const para of draft.result.paragraphs) {
      nodes.push(heading(para.title || sectionTitles[para.section] || "Others", para.source));
      for (const s of para.sentences) nodes.push(...sentence(s.text, s.issues));
    }
    if (draft.result.impression.length) {
      nodes.push(heading("Impression", null));
      for (const i of draft.result.impression) {
        const [p, ...rest] = sentence(i.text, i.issues);
        const span = document.createElement("span");
        span.className = "source";
        span.textContent = `（${SOURCE_LABELS[i.source] || i.source}）`;
        p.appendChild(span);
        nodes.push(p, ...rest);
      }
    }
    view.replaceChildren(...nodes);
    showList("draft-warnings", draft.result.warnings || []);
  }

  // answered：回答補充問題後重新產生（同一份輸入，保留答案）；否則是醫師按「產生草稿」
  async function generate(answered = false) {
    if (el("generate").disabled && !answered) return;   // 送出中（含 Ctrl+Enter）不重複送出，避免佔用共用的 LLM 佇列
    const keywords = el("keywords").value;
    if (edited && !window.confirm("報告已修改過，重新產生會取代目前的報告，確定嗎？")) return;
    checklistKeywords = null;
    const seq = ++draftSeq;
    if (!answered && isNextReport(keywords)) forgetAnswers();
    if (!answered) {                     // 勾選已複製過：換下一份，不沿用上一位病人手動改的勾選
      for (const group of copiedGroups) manualGroups.delete(group);
      copiedGroups.clear();
    }
    ++prefillSeq;
    prefilling = false;
    showNotes([]);
    showReview([]);
    clearTimeout(pollTimer);
    const replaces = draft && draft.id && !finished() ? draft.id : null;   // 舊的還沒完成就取消，不佔用共用的佇列
    draft = null;
    resetReport();
    renderDraft();
    showList("keyword-errors", []);
    setStatus("送出中…");
    el("generate").disabled = true;
    const data = await request("/api/drafts", { ...draftBody(keywords), replaces });
    if (seq !== draftSeq) return;
    el("generate").disabled = false;
    if (data.errors && data.errors.length) {
      setStatus("");
      showList("keyword-errors", data.errors);
      questions = [];
      renderQuestions();
      return;
    }
    if (!answered) markCarried(keywords);
    draft = { keywords, id: data.id, status: data.status, result: data.result };
    questions = data.questions || [];
    renderQuestions();
    setStatus(statusText(data));
    renderDraft();
    prefillAndCompose();
    if (!finished()) pollTimer = setTimeout(() => poll(seq), POLL_MS);
  }

  async function poll(seq) {
    if (seq !== draftSeq || !draft) return;
    const data = await request(`/api/drafts/${encodeURIComponent(draft.id)}`);
    if (seq !== draftSeq) return;
    if (data.notFound) {
      draft.lost = true;               // 報告仍是關鍵字原文：不能複製，請醫師重新產生
      setStatus("找不到這份草稿（可能已逾時或服務重新啟動），請重新產生");
      updateCopy();
      return;
    }
    if (data.errors && data.errors.length) {
      setStatus(`${data.errors[0]}，稍後自動重試`);
      pollTimer = setTimeout(() => poll(seq), POLL_MS * 2);
      return;
    }
    draft.status = data.status;
    setStatus(statusText(data));
    if (data.result) {
      draft.result = data.result;
      renderDraft();
      if (prefilling) updateCopy();      // 勾選回來後會組合，不先用舊的勾選
      else compose();
      return;
    }
    pollTimer = setTimeout(() => poll(seq), POLL_MS);
  }

  // ---------- 自動勾選肺癌勾選表 ----------

  // 依輸入的發現更新「肺癌勾選表」分頁的勾選（規則在後端 app/prefill.py），再組合報告
  let checklistKeywords = null;

  async function generateChecklist() {
    const text = el("keywords").value;
    if (el("generate").disabled || prefilling) return;
    if (!document.querySelector('input[name="t"]')) {
      showList("keyword-errors", ["肺癌勾選表尚未載入，請稍後再試"]);
      return;
    }
    if (!text.trim() || mode === "revise" || keywordsChanged()) {
      showList("keyword-errors", [mode === "revise" ? "請先切回新勾選表" :
        keywordsChanged() ? "已有其他草稿，請先全部清除或重新產生草稿" : "請輸入發現，一行一項"]);
      return;
    }
    if (manualGroups.size && !window.confirm("將保留手動修改。請確認是同一位病人，換病人請先全部清除。繼續嗎？")) return;
    if (!draft) {
      forgetReviews();
      checklistKeywords = text;
    }
    showList("keyword-errors", []);
    el("attach-lung-form").checked = true;
    const button = el("generate-checklist");
    button.disabled = true;
    try {
      await prefillAndCompose();
    } finally {
      button.disabled = false;
    }
  }

  async function prefillAndCompose() {
    const source = draft ? draft.keywords : checklistKeywords;
    const seq = ++prefillSeq;
    prefilling = false;
    showNotes([]);
    if (source === null || !el("attach-lung-form").checked || mode === "revise") {
      showReview([]);
      compose();
      return;
    }
    prefilling = true;
    composeOk = false;                   // 用新的勾選重新組合之前不能複製
    updateCopy();
    const data = await request("/api/lung-form/prefill", { text: source, answers: draft ? answers : {}, reviews });
    if (seq !== prefillSeq) return;
    prefilling = false;
    if (mode === "revise" || !el("attach-lung-form").checked) return;   // 切換時已另外重新組合
    // 沒有結果時也要清掉沒動過的欄位，避免留下上一份的勾選
    const current = readForm();
    const next = { ...(data.form || {}) };
    const same = (a, b) => String(a || "") === String(b || "");
    // 醫師改過大小或部位：伺服器依原本的大小、部位判斷的分期不能用
    const moved = manualGroups.has("location") && !same(current.location, next.location);
    const resized = manualGroups.has("size") && !same(current.size_cm, next.size_cm);
    const dropped = moved ? ["t", "n", "m"] : resized ? ["t"] : [];
    for (const group of dropped) next[group] = [];
    for (const group of [...manualGroups]) {
      next[group] = current[group];
      if (group === "size") next.size_cm = current.size_cm;
      if (group === "location") next.location_other = current.location_other;
    }
    fillForm(next);
    schedule();                        // app.js：更新勾選表分頁的預覽
    const notes = (data.notes || []).filter((n) => !manualGroups.has(n.field) && !dropped.includes(n.field));
    showNotes([
      ...(data.errors || []).map((text) => ({ text, filled: false })),
      ...(manualGroups.size ? [{ text: "手動改過的勾選照舊保留，沒有自動更改；請確認是同一位病人", filled: false }] : []),
      ...(dropped.some((g) => !manualGroups.has(g)) ? [{ text: STAGE_NOTE, filled: false }] : []),
      ...notes,
    ]);
    if (data.unclear) showReview(data.unclear);
    else restoreReview();
    compose();
  }

  const STAGE_NOTE = "改過大小或部位，原本依輸入勾選的分期已取消，請自行勾選";

  // 改了大小或部位：取消依舊內容自動勾的分期（醫師手動勾的保留）
  function dropAutoStage(group) {
    if (!el("attach-lung-form").checked || (!draft && checklistKeywords === null)) return;
    const affected = { size: ["t"], location: ["t", "n", "m"] }[group] || [];
    const boxes = affected.filter((g) => !manualGroups.has(g))
      .flatMap((g) => [...document.querySelectorAll(`input[name="${g}"]:checked`)]);
    if (!boxes.length) return;
    for (const box of boxes) box.checked = false;
    showNotes([{ text: STAGE_NOTE, filled: false }]);
  }

  function showNotes(notes) {
    el("prefill-notes").replaceChildren(...notes.map((n) => {
      const li = document.createElement("li");
      li.className = n.filled ? "filled" : "blank";
      li.textContent = n.filled ? `已勾選 ${n.text}` : n.text;
      return li;
    }));
  }

  // 看不懂的發現逐項請醫師確認；規則只略過確認「與分期無關」的，分期仍由後端規則決定
  function showReview(items) {
    reviewItems = items;
    const box = el("prefill-review");
    const shown = JSON.stringify(items.map((u) => [u.id, u.value]));
    box.hidden = items.length === 0;
    if (shown === reviewShown) return;
    reviewShown = shown;
    const focused = box.contains(document.activeElement) ? document.activeElement.id : "";
    const hint = document.createElement("p");
    hint.textContent = "系統看不懂以下發現，請逐項確認是否與肺癌分期有關（確認無關前，不會自動勾選受影響的 T、N、M）：";
    box.replaceChildren(...(items.length ? [hint] : []), ...items.map(renderReview));
    if (focused && el(focused)) el(focused).focus();
  }

  // 連線失敗：答案沒有生效，畫面回到伺服器最近一次的狀態，醫師可以再按一次
  function restoreReview() {
    for (const id of Object.keys(reviews)) delete reviews[id];
    for (const u of reviewItems) if (u.value) reviews[u.id] = u.value;
    reviewShown = "";
    showReview(reviewItems);
  }

  function renderReview(u) {
    const set = document.createElement("fieldset");
    if (u.value) set.className = "answered";
    const legend = document.createElement("legend");
    legend.textContent = u.text;
    set.appendChild(legend);
    if (!u.can_dismiss) {
      set.append("可能影響分期，請自行勾選 T、N、M");
      return set;
    }
    for (const [value, text] of [["unrelated", "與分期無關"], ["related", "可能有關，我自行勾選"]]) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "radio";
      input.id = `review-${u.id}-${value}`;
      input.name = `review-${u.id}`;
      input.checked = u.value === value;
      input.addEventListener("change", () => {
        reviews[u.id] = value;
        prefillAndCompose();
      });
      label.append(input, ` ${text}`);
      set.appendChild(label);
    }
    return set;
  }

  function markFormCopied() {
    for (const group of manualGroups) copiedGroups.add(group);
  }

  function forgetManual() {
    manualGroups.clear();
    copiedGroups.clear();
  }

  function onFormEdit(event) {
    if (mode === "revise") return;       // 修訂分期的勾選來自貼上的原勾選表，不算這份報告的
    const group = FORM_GROUPS[event.target.id] || event.target.name;
    if (!group) return;
    manualGroups.add(group);
    dropAutoStage(group);
    copiedGroups.delete(group);          // 複製之後才填的，屬於下一份
  }

  // ---------- 組合報告 ----------

  const REVISE_MESSAGE = "「肺癌勾選表」分頁目前是修訂分期：修訂版請在該分頁另外複製，或切回「新勾選表」";

  async function compose() {
    if (!draft || !draft.result) return;
    const seq = ++composeSeq;
    const attach = el("attach-lung-form").checked;
    if (attach && mode === "revise") {
      composeOk = false;
      showList("report-errors", [REVISE_MESSAGE]);
      showList("report-warnings", []);
      updateCopy();
      return;
    }
    const format = formatOf(draft.keywords);
    const result = draft.result;
    const data = await request("/api/report/compose", {
      lung_form: attach ? readForm() : null,
      keywords: draft.keywords,
      answers,
      fields: currentFields(format),
      paragraphs: result.paragraphs.map((p) => ({
        kind: p.kind, title: p.title, section: p.section, source: p.source, text: p.sentences.map((s) => s.text).join(" "),
      })),
      impression: result.impression.map((i) => i.text),
      recommendation: result.recommendation,
    });
    if (seq !== composeSeq) return;  // 只用最新一次的結果
    composeOk = Boolean(data.text) && !(data.errors && data.errors.length);
    showList("report-errors", data.errors || []);
    showList("report-warnings", [...carriedWarnings(format), ...(data.warnings || []).map(quoteLines)]);
    const text = data.text || null;
    if (text && edited && text !== composedText) {
      pendingText = text;              // 醫師改過報告：不直接蓋掉，讓醫師決定（決定前不能複製）
      el("report-update").hidden = false;
    } else if (edited) {
      pendingText = null;              // 又變回和報告框來源相同的結果（例如勾選改回去）
      el("report-update").hidden = true;
    } else {
      setReport(text);
    }
    updateCopy();
  }

  // 提醒中的「第 n 行」換成醫師寫的那一行，不必數行號（只在瀏覽器內，伺服器不回填輸入內容）
  function quoteLines(text) {
    const lines = draft ? draft.keywords.split(/\r\n|\r|\n/) : [];
    return text.replace(/第 (\d+) 行/g, (whole, n) => {
      const line = (lines[n - 1] || "").trim();
      if (!line) return whole;
      return `「${line.length > 40 ? `${line.slice(0, 40)}…` : line}」`;
    });
  }

  function setReport(text) {
    composedText = text;
    pendingText = null;
    edited = false;
    el("report-update").hidden = true;
    el("report-text").value = text ? text.replace(/\r\n/g, "\n") : "";
    scheduleCheck(0);
    updateCopy();
  }

  function resetReport() {
    ++composeSeq;
    composeOk = false;
    composedText = null;
    pendingText = null;
    edited = false;
    el("report-update").hidden = true;
    el("report-text").value = "";
    el("report-text").classList.remove("stale");
    showList("report-errors", []);
    showList("report-warnings", []);
    showList("report-checks", []);
    updateCopy();
  }

  // ---------- 檢查與字數 ----------

  function reportText() {
    return el("report-text").value.replace(/\r\n|\r|\n/g, "\r\n");
  }

  function scheduleCheck(delay = 500) {
    clearTimeout(checkTimer);
    checkTimer = setTimeout(check, delay);
    updateChars();
  }

  async function check() {
    const text = reportText();
    if (!text.trim()) {
      showList("report-checks", []);
      return;
    }
    const data = await request("/api/report/check", { text });
    if (text !== reportText()) return;  // 檢查途中又改過：等下一次
    if (data.errors && data.errors.length) {
      showList("report-checks", data.errors);
      return;
    }
    showList("report-checks", (data.issues || []).map((i) => (i.line ? `第 ${i.line} 行：${i.message}` : i.message)));
  }

  function updateChars() {
    const text = el("report-text").value;
    const chars = el("report-chars");
    if (!text) {
      chars.textContent = "";
      return;
    }
    const count = [...text.replace(/\r\n/g, "\n")].length;  // 換行算一字（與後端 char_count 相同）
    chars.textContent = `字數 ${count} / 4000`;
    chars.classList.toggle("over", count > 4000);
  }

  // ---------- 複製 ----------

  function keywordsChanged() {
    return draft !== null && el("keywords").value !== draft.keywords;
  }

  function updateCopy() {
    // LLM 還沒完成、關鍵字改過但還沒重新產生時不能複製，避免貼上未完成或舊的草稿
    // 有還沒套用的新結果（醫師改過報告後勾選表改了、LLM 才完成）時不能複製，避免貼上舊的內容
    const ready = finished() && composeOk && !prefilling && pendingText === null && !keywordsChanged()
      && el("report-text").value.trim() !== "";
    el("report-copy").disabled = !ready;
    el("report-text").classList.toggle("stale", keywordsChanged());
  }

  async function onCopy() {
    let message;
    if (el("report-copy").disabled) {
      message = "草稿尚未完成，請稍候再按";
    } else {
      message = (await copyText(reportText())) ? "已複製" : "複製失敗，請手動選取報告文字複製";
      copied = true;                     // 之後填的欄位算下一份
      markFormCopied();
      freshFields.clear();
    }
    el("report-copy-status").textContent = message;
    clearTimeout(statusTimer);
    statusTimer = setTimeout(() => { el("report-copy-status").textContent = ""; }, 3000);
  }

  // ---------- 分頁與啟動 ----------

  function showApp(name) {
    el("report-app").hidden = name !== "report";
    el("lung-app").hidden = name !== "lung";
    el("lung-modes").hidden = name !== "lung";
    el("app-report").classList.toggle("active", name === "report");
    el("app-lung").classList.toggle("active", name === "lung");
  }

  function clearAll() {
    if (edited && !window.confirm("報告已修改過，全部清除後無法復原，確定嗎？")) return;
    checklistKeywords = null;
    ++draftSeq;
    clearTimeout(pollTimer);
    draft = null;
    el("keywords").value = "";
    // 勾選表分頁的勾選也清掉，避免把上一位病人的勾選表附到下一份報告
    el("attach-lung-form").checked = false;
    fillForm({});
    forgetManual();
    ++prefillSeq;
    prefilling = false;
    showNotes([]);
    showReview([]);
    schedule();                        // app.js：更新勾選表分頁的預覽
    for (const name of Object.keys(fieldValues)) delete fieldValues[name];
    forgetAnswers();
    renderQuestions();
    freshFields.clear();
    carried.clear();
    copied = false;
    lastKeywords = null;
    el("report-fields").replaceChildren();
    showList("keyword-errors", []);
    setStatus("");
    el("generate").disabled = false;
    renderDraft();
    resetReport();
    renderFields();                    // 統一格式的欄位（顯影劑、Clinical Information）清空後要再出現
    syncHelp();
  }

  async function init() {
    el("app-report").addEventListener("click", () => showApp("report"));
    el("app-lung").addEventListener("click", () => showApp("lung"));
    el("keywords").addEventListener("input", onKeywordsInput);
    el("insert-example").addEventListener("click", insertExample);
    el("keywords").addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        generate();
      }
    });
    el("report-fields").addEventListener("input", (event) => {
      const name = event.target.name;
      fieldValues[name] = event.target.value;
      carried.delete(name);
      if (el("keywords").value === lastKeywords && !copied) freshFields.delete(name);
      else freshFields.add(name);
      composeOk = false;                 // 新結果回來前不能複製舊的內容
      updateCopy();
      clearTimeout(fieldTimer);
      fieldTimer = setTimeout(compose, 300);
    });
    el("report-text").addEventListener("input", () => {
      edited = el("report-text").value.replace(/\n/g, "\r\n") !== composedText;
      updateCopy();
      scheduleCheck();
    });
    el("report-apply").addEventListener("click", () => setReport(pendingText));
    el("report-keep").addEventListener("click", () => {
      // 醫師明確選擇保留自己的修改：以新結果為比較基準，之後相同的結果不再提示
      composedText = pendingText;
      pendingText = null;
      el("report-update").hidden = true;
      updateCopy();
    });
    // 附上勾選表：勾選、勾選表分頁的勾選或新／修訂切換改變時重新組合
    let formTimer = null;
    const recomposeForm = () => {
      if (!el("attach-lung-form").checked) return;
      composeOk = false;                 // 新結果回來前不能複製舊的勾選表
      updateCopy();
      clearTimeout(formTimer);
      formTimer = setTimeout(compose, 300);
    };
    el("attach-lung-form").addEventListener("change", () => {
      composeOk = false;
      updateCopy();
      prefillAndCompose();
    });
    // 先記下醫師動過哪些欄位，再重新組合
    el("form").addEventListener("input", onFormEdit);
    el("form").addEventListener("change", onFormEdit);
    el("form").addEventListener("input", recomposeForm);
    el("form").addEventListener("change", recomposeForm);
    el("mode-new").addEventListener("click", () => {
      composeOk = false;
      updateCopy();
      setTimeout(prefillAndCompose, 0);  // app.js 的 setMode 可能比較晚註冊，等 mode 改好
    });
    el("copy").addEventListener("click", markFormCopied);     // 勾選表分頁自己的複製
    document.addEventListener("original-loaded", forgetManual);   // 讀入成功才算，失敗時勾選沒變   // 勾選換成原勾選表的內容
    el("mode-revise").addEventListener("click", () => { showReview([]); recomposeForm(); });
    el("clear").addEventListener("click", () => { checklistKeywords = null; ++prefillSeq; prefilling = false; forgetManual(); forgetReviews(); showNotes([]); recomposeForm(); });
    const checklist = document.createElement("button");
    checklist.type = "button";
    checklist.id = "generate-checklist";
    checklist.textContent = "依關鍵字產生肺癌勾選表";
    checklist.addEventListener("click", generateChecklist);
    el("goto-lung").before(checklist);
    el("goto-lung").addEventListener("click", () => showApp("lung"));
    el("generate").addEventListener("click", () => generate());
    el("clear-report").addEventListener("click", clearAll);
    el("report-copy").addEventListener("click", onCopy);
    showApp("report");
    // 格式與欄位最後才載入：載入前輸入與按鈕已可使用，載入後依目前的格式補上
    const data = await request("/api/report/options");
    if (data.errors) {
      // 沒有格式選項：請醫師直接在關鍵字寫「格式:」，範例按鈕停用
      showList("keyword-errors", ["無法載入報告格式，請重新整理頁面，或稍後再試"]);
      el("insert-example").disabled = true;
      return;
    }
    renderOptions(data);
    renderFields();
    syncHelp();
  }

  init();
})();
