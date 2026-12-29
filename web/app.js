// 肺癌勾選表的單頁前端：勾選 → 即時預覽 → 複製。
// 分期與輸出全部由後端規則產生（/api/lung-form*），這裡只負責畫面。
// 不使用任何瀏覽器儲存（本機儲存、cookie 等）：原勾選表只放在這個分頁的記憶體，關閉即消失。
"use strict";

const $ = (id) => document.getElementById(id);
const LIST_FIELDS = ["modality", "location", "t", "n", "m"];
const INLINE_FIELDS = ["modality", "location"];
const SUB_OPTIONS = ["N2a", "N2b", "M1c1", "M1c2"];  // 模板中縮排在上層選項下的細項

let mode = "new";          // "new" 或 "revise"
let originalText = null;   // 修訂分期：已讀入的原勾選表（只在記憶體）
let currentText = null;    // 預覽中的輸出（CRLF），複製用
let requestSeq = 0;
let timer = null;
let statusTimer = null;

// ---------- 選項 ----------

function shortLabel(option) {
  if (option.value === "Other") return "Other";
  return option.label;
}

function renderOptions(options) {
  for (const field of LIST_FIELDS) {
    const box = document.querySelector(`.options[data-field="${field}"]`);
    if (INLINE_FIELDS.includes(field)) box.classList.add("inline");
    let group = null;
    for (const option of options.filter((o) => o.field === field)) {
      if (option.group && option.group !== group) {
        const heading = document.createElement("div");
        heading.className = "group";
        heading.textContent = option.group;
        box.appendChild(heading);
      }
      group = option.group;
      const label = document.createElement("label");
      if (option.group) label.classList.add("grouped");
      if (SUB_OPTIONS.includes(option.value)) label.classList.add("sub");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.name = field;
      input.value = option.value;
      label.append(input, " " + shortLabel(option));
      box.appendChild(label);
    }
  }
}

// ---------- 讀取與填入勾選 ----------

function readForm() {
  const form = {};
  const date = $("imaging-date").value.trim();
  if (date) form.imaging_date = date;
  for (const field of LIST_FIELDS) {
    form[field] = [...document.querySelectorAll(`input[name="${field}"]:checked`)].map((i) => i.value);
  }
  const size = document.querySelector('input[name="size"]:checked');
  form.size = size && size.value ? size.value : null;
  const cm = $("size-cm").value.trim();
  form.size_cm = cm || null;
  // 可填文字的欄位照寫送出（空白由後端視為沒填，印模板的 ____ 或空白行）
  form.protocol = $("protocol").value;
  form.location_other = $("location-other").value;
  form.other_findings = $("other-findings").value;
  return form;
}

function fillForm(form) {
  $("imaging-date").value = form.imaging_date || "";
  for (const field of LIST_FIELDS) {
    for (const input of document.querySelectorAll(`input[name="${field}"]`)) {
      input.checked = (form[field] || []).includes(input.value);
    }
  }
  for (const radio of document.querySelectorAll('input[name="size"]')) {
    radio.checked = radio.value === (form.size || "");
  }
  $("size-cm").value = form.size_cm || "";
  $("protocol").value = form.protocol || "";
  $("location-other").value = form.location_other || "";
  $("other-findings").value = form.other_findings || "";
}

// ---------- 預覽 ----------

function showList(id, items) {
  const list = $(id);
  list.replaceChildren(...items.map((text) => {
    const li = document.createElement("li");
    li.textContent = text;
    return li;
  }));
}

function show(result) {
  currentText = result.text || null;
  $("preview").classList.remove("stale");
  $("preview").textContent = currentText || "";
  $("copy").disabled = !currentText;
  showList("errors", result.errors || []);
  showList("warnings", result.warnings || []);
  const chars = $("chars");
  if (currentText) {
    chars.textContent = `字數 ${result.chars} / ${result.max_chars}`;
    chars.classList.toggle("over", result.chars > result.max_chars);
  } else {
    chars.textContent = "";
  }
  $("suggested-t").textContent = result.suggested_t ? `依大小建議：${result.suggested_t}` : "";
}

async function postJson(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);
  if (!data || (!response.ok && !data.errors)) {
    return { errors: [`伺服器回應錯誤（${response.status}），請稍後再試`] };
  }
  return data;
}

async function update() {
  const seq = ++requestSeq;
  let result;
  try {
    if (mode === "revise") {
      if (originalText === null) {
        result = { errors: ["請先貼上原勾選表並按「讀入原勾選表」"] };
      } else {
        result = await postJson("/api/lung-form/revise", {
          original_text: originalText, revised: readForm(), conf_date: $("conf-date").value.trim(),
        });
      }
    } else {
      result = await postJson("/api/lung-form", readForm());
    }
  } catch (e) {
    result = { errors: ["無法連線到伺服器"] };
  }
  if (seq === requestSeq) show(result);  // 只顯示最新一次的結果
}

function schedule() {
  // 新結果回來前不能複製，避免貼上改勾選之前的輸出
  currentText = null;
  $("copy").disabled = true;
  $("preview").classList.add("stale");
  clearTimeout(timer);
  timer = setTimeout(update, 200);
}

// ---------- 修訂分期 ----------

function setMode(next) {
  mode = next;
  $("mode-new").classList.toggle("active", mode === "new");
  $("mode-revise").classList.toggle("active", mode === "revise");
  $("revise-box").hidden = mode !== "revise";
  schedule();
}

async function loadOriginal() {
  const text = $("original").value;
  clearTimeout(timer);
  const seq = ++requestSeq;  // 讓尚未回來的預覽結果作廢，不蓋掉讀入的結果
  currentText = null;        // 讀入完成前不能複製舊的預覽
  $("copy").disabled = true;
  $("preview").classList.add("stale");
  let result;
  try {
    result = await postJson("/api/lung-form/parse", { text });
  } catch (e) {
    result = { errors: ["無法連線到伺服器"] };
  }
  if (seq !== requestSeq) return;
  if ($("original").value !== text) {  // 讀入途中貼上框又被改過：不採用舊內容
    originalText = null;
    schedule();
    return;
  }
  if (!result.form) {
    originalText = null;
    show({ errors: (result.errors || []).map((e) => `原勾選表：${e}`) });
    return;
  }
  originalText = text;
  fillForm(result.form);
  document.dispatchEvent(new Event("original-loaded"));   // report.js：勾選已換成原勾選表的內容
  schedule();
}

// ---------- 複製 ----------

function legacyCopy(text) {
  // textarea 的值會把 CRLF 正規化成 LF，所以在 copy 事件中直接放入原文
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  const onCopy = (event) => {
    event.clipboardData.setData("text/plain", text);
    event.preventDefault();
  };
  document.addEventListener("copy", onCopy);
  try {
    return document.execCommand("copy");
  } catch (e) {
    return false;
  } finally {
    document.removeEventListener("copy", onCopy);
    area.remove();
  }
}

async function copyText(text) {
  // navigator.clipboard 只在 HTTPS 或 localhost 可用；以 IP 位址的 http 網址開啟時改用 execCommand
  if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      // 權限被拒等情況：改用備用方案
    }
  }
  return legacyCopy(text);
}

async function onCopy() {
  let message;
  if (!currentText) {
    message = "預覽更新中，請稍候再按";
  } else {
    message = (await copyText(currentText)) ? "已複製" : "複製失敗，請手動選取下方文字複製";
  }
  $("copy-status").textContent = message;
  clearTimeout(statusTimer);
  statusTimer = setTimeout(() => { $("copy-status").textContent = ""; }, 3000);
}

// ---------- 啟動 ----------

async function init() {
  try {
    const response = await fetch("/api/lung-form/options");
    renderOptions(await response.json());
  } catch (e) {
    show({ errors: ["無法載入勾選表選項，請重新整理頁面"] });
    return;
  }
  $("form").addEventListener("input", schedule);
  // 方框與單選用 change；文字欄位已由 input 處理。文字欄位失焦時的 change 不重算，
  // 否則打完大小直接按「複製」時，按鈕會在這次點擊前被停用
  $("form").addEventListener("change", (event) => {
    if (event.target.type === "checkbox" || event.target.type === "radio") schedule();
  });
  $("size-cm").addEventListener("input", () => {
    const measurable = document.querySelector('input[name="size"][value="measurable"]');
    if ($("size-cm").value.trim()) {
      measurable.checked = true;
    } else if (measurable.checked) {
      document.querySelector('input[name="size"][value=""]').checked = true;  // 清空大小時取消 Measurable
    }
  });
  $("location-other").addEventListener("input", () => {
    // 比照大小與 Measurable：填了 Other 部位就勾 Other（清空時不取消，Other 可以不填部位）
    if ($("location-other").value.trim()) {
      document.querySelector('input[name="location"][value="Other"]').checked = true;
    }
  });
  $("original").addEventListener("input", () => {
    // 貼上框改了內容就要重新讀入，避免沿用前一份原勾選表
    if (originalText !== null) {
      originalText = null;
      schedule();
    }
  });
  $("conf-date").addEventListener("input", schedule);
  $("load-original").addEventListener("click", loadOriginal);
  $("mode-new").addEventListener("click", () => setMode("new"));
  $("mode-revise").addEventListener("click", () => setMode("revise"));
  $("copy").addEventListener("click", onCopy);
  $("clear").addEventListener("click", () => { fillForm({}); schedule(); });
  schedule();
}

init();
