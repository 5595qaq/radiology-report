# 實作順序

一次只做一項。每項完成後跑 `pytest` 全部通過、commit，再做下一項。括號內是給 AI 助手的指令範例。

## 第一週：肺癌勾選表（全部用規則）

1. **專案骨架**
   > 依 CLAUDE.md 的資料夾結構建立 FastAPI 專案骨架、requirements.txt 和一個 /health API。先不要實作任何功能。

2. **F5 分期計算**
   > 實作 `app/staging.py`：輸入 T、N、M 字串，回傳總分期或錯誤原因。用 `tests/staging_cases.csv` 寫參數化測試，全部通過為止。依 docs/spec.md 的分期表。

3. **F4 勾選表輸出**
   > 實作 `app/lung_form.py`：輸入勾選結果（Pydantic model），用 `data/templates/lung_form.txt` 產生勾選表文字。勾選的項目把 □ 換成 ■，其餘保持 □；輸出 CRLF。測試：把 `data/samples/lung_form/example_with_free_text.txt` 的勾選狀態輸入後，輸出要與原檔的勾選表部分逐字相同（IMP 行除外）。

4. **IMP 與總分期**
   > 由勾選結果自動產生 IMP 行（含總分期），並在 M1c、N2 未細分時回傳錯誤。

5. **依大小建議 T 類別、勾選檢查**
   > 依腫瘤大小提醒 T 類別是否相符；M1c 未細分、勾選互斥選項時提醒。

6. **F11 修訂分期**
   > 以原勾選結果為基礎修改，輸出「修訂版在上、原版在下」，標題加註修訂日期。用 `data/samples/lung_form/example_revised_staging.txt` 對照，但取消的選項一律印 □。

7. **最小前端**
   > 在 `web/` 做一個單頁：勾選表的勾選介面、即時預覽輸出文字、字數顯示、複製按鈕。複製按鈕先用 `navigator.clipboard`，不可用時（非 HTTPS）改用 `document.execCommand('copy')`；複製出的文字須保留 CRLF。驗收時要從另一台電腦以 `http://<IP>` 開啟並實際貼上測試（見 docs/spec.md「部署架構」）。

## 第二週：自由文字報告

8. **F1 格式與正常段落**：讀 `config/formats/*.yaml`，未輸入的段落套用正常句（2026/12/31 起統一格式不印正常句，只有格式 A–D 套用）。
9. **關鍵字解析**：解析 docs/spec.md 的關鍵字輸入格式。
10. **常見句型**：用設定檔的 `phrases` 產生穩定 GGO、術後變化等固定句子。
11. **F2／F3 接 LLM**：其餘異常交給 Ollama 寫成句子（prompt 內附醫師原文範例），輸出後逐句比對關鍵字。開發基準模型 Qwen3-8B 要關閉思考模式，但 `LLMClient` 目前沒有這個設定，要在本項加上（例如以環境變數設定送給伺服器的額外欄位：Ollama 的 `think`、llama.cpp／vLLM 的 `chat_template_kwargs`），並寫測試。
12. **F6／F7／F8 檢查**：一致性、拼字、日期格式、字數。
13. **反向測試**：從 `data/samples/free_text/` 每份報告抽出關鍵字，重新產生後與原文比對，統計差異。
   **模型與推論伺服器比較**（併入本項，在 #11、#12 完成後做；見 docs/decisions.md 2026/12/21）
   > 用同一組反向測試資料比較候選模型，選出正式環境用的模型與推論伺服器。比較程式放在 `bench/`（不放進 `pytest`，CI 不跑），以 `LLMClient` 呼叫，換模型或伺服器只改環境變數。
   > - 候選模型：Qwen3-8B（開發基準）、Qwen3.5-9B、Gemma 4 E4B；Mac mini 為 16GB，不試 12B 以上。一律 4-bit、`temperature` 0、**關閉思考模式**（用 #11 加上的設定；各伺服器方式不同，結果要記錄用了哪種方式，並確認輸出沒有 `<think>` 段落）。
   > - 比較項目（每個模型、每份範例各跑一次）：
   >   1. JSON 解析成功率；
   >   2. 多寫的內容：輸出中出現關鍵字沒有的數字（大小、日期）、左右側、肺葉的句數，用 #11 的逐句比對程式計算（規則 2，最重要）；
   >   3. 速度：單一請求的時間（含第一次載入模型），以及同時 3、5 個請求時每個請求的等待時間；
   > - 推論伺服器：在 Mac mini 上用同一個模型比較 Ollama 與 llama.cpp `llama-server`，同時 1、3、5 個請求的等待時間。`LLMClient` 預設 `LLM_MAX_CONCURRENT=1` 會在程式內排隊，測同時請求時要把它設成與伺服器同時處理數相同（`OLLAMA_NUM_PARALLEL`、`llama-server --parallel`，例如都設 4），否則兩者測出來一樣；同時記錄記憶體用量（每多一個同時請求就多一份 KV cache）。
   > - 只用 `data/samples/` 的去識別化資料，不可用真實病人資料。不做醫師盲評：醫師在最後審閱時把關，有問題會回報。
   > - report_03、06、09 的句子是 prompt 的範例（`app/prompts/sentence_examples.yaml`），統計時排除或另外列出。
   > - 結果整理成表（只放統計數字，不放輸出原文），寫入 `docs/decisions.md` 選定的那一列。若正式環境改用 Ollama 以外的伺服器，`CLAUDE.md` 與 docs/spec.md「部署架構」要由人修改。
   >
   > 狀態（2026/12/22）：反向測試工具已完成（`bench/reverse_test.py`，關鍵字 `bench/reverse_keywords.yaml` 由 AI 依範例整理、未經醫師確認；`python -m bench.reverse_test`）。Qwen3-8B 在開發電腦（Docker 容器）跑完第 1、2 項，結果見 `bench/results/reverse-qwen3-8b-20261222.md`：不含 prompt 範例的 17 份中 13 份呼叫 LLM，JSON 13／13 成功、回覆都沒有思考內容（另以不關閉思考模式驗證過計數有效）、LLM 句子 59 句被標示 0 句、漏寫關鍵字與 Impression 漏段皆 0（人工逐句讀過，未見多寫的大小、日期、左右側、肺葉）。尚未做：其他候選模型（需下載）、第 3 項速度與同時請求、推論伺服器比較（需在 Mac mini 上測）。
   >
   > 狀態（2026/12/23）：速度測試工具已完成（`bench/speed_test.py`，`python -m bench.speed_test --server ollama --server-parallel 1 --cold`）：第一次請求（含載入模型，只限 Ollama）、同時 1、3、5 個請求的排隊等待／生成／總等待、記憶體峰值（Ollama /api/ps、伺服器 RSS、macOS vm_stat），同時生成數照 `LLM_MAX_CONCURRENT`，結果寫入 `bench/results/speed-…md`（只有統計數字）。在開發電腦試跑過（Docker 的 Ollama，只同時處理 1 個請求）：把 `LLM_MAX_CONCURRENT` 設成 3 時程式內不排隊，但伺服器內部排隊，總等待不變——在 Mac mini 比較時伺服器的同時處理數（`OLLAMA_NUM_PARALLEL`、`llama-server --parallel`）要一起設定。尚未在 Mac mini 上跑。

## 共通（專案骨架完成後即可做）

14. **Log 設定與防洩漏測試**
   > 依 docs/spec.md「Log」一節設定 log：只記運作狀況、存本機、輪替保留 30 天。寫測試：送出含 `SENTINEL_1234` 的輸入（含正常與觸發錯誤的情況），確認 log 中找不到該字串。

15. **安裝與更新**（`docs/deploy.md`）：離線更新包、`update.command`／`rollback.command`、失敗自動回滾、`/health` 回報版本號。之後最小前端（#7）的畫面要顯示版本號（取自 `/health` 或 `app.version`）。
   > 狀態：已完成。離線更新包、更新與回滾、失敗自動回滾、`/health` 版本號見 #22；畫面顯示版本號見 #7；#16 之後補上更新前檢查記憶體中的草稿（`/health/drafts`）。尚未在 Mac mini 實際安裝過（待院內 IT 確認事項，見 docs/spec.md「部署架構」），第一次發版（VERSION、CHANGELOG.md）由人決定時間。

16. **非同步產生與排隊位置**（在 #11 接上 LLM 之後做；見 docs/decisions.md 2026/12/21。排隊等待上限與數量待醫師確認，見 docs/spec.md 待確認清單）
   > 以 Python 標準庫 `asyncio` 在記憶體中實作工作佇列，取代 `app/llm.py` 只用 Semaphore 的同步等待，不使用 Redis、Celery 等外部服務。
   > - `POST /api/drafts` 立即回傳工作編號與規則產生的部分（正常句、常見句型、勾選表、分期）；前端每 1–2 秒查詢 `GET /api/drafts/{id}`，顯示「排隊中，前面還有 N 位」「產生中」，完成後補上異常句與 Impression。
   > - 依抵達順序處理，同時生成數仍受 `LLM_MAX_CONCURRENT` 限制。
   > - 排隊上限另設，不沿用同步版 30 秒的 `LLM_QUEUE_TIMEOUT`：`DRAFT_MAX_WAIT`（排隊最久幾秒，暫定 300）、`DRAFT_MAX_QUEUED`（最多幾份排隊，暫定 20，超過時直接回報忙碌、只給規則部分）。
   > - 工作狀態：`queued`、`running`、`done`、`failed`。排隊逾時、LLM 連線失敗、生成逾時、輸出不是 JSON 一律轉成 `failed`，附固定的中文訊息並保留規則部分；背景工作要接住所有例外，不可出現「Task exception was never retrieved」，訊息與 traceback 不含報告內容。
   > - 醫師離開就取消：超過 90 秒沒有查詢的工作（原寫 30 秒，因瀏覽器在背景會降低查詢頻率而調整，見 docs/decisions.md），排隊中的移出佇列、生成中的取消呼叫（Ollama 是否真的停止生成，依 docs/risks.md 實測）。
   > - 結果只放記憶體，不寫入硬碟或 log。`done`／`failed` 的工作在第一次取走後再保留 60 秒（重新整理或回應遺失時可再取一次），最多保留 10 分鐘，然後刪除。
   > - 工作編號用無法猜測的隨機值（`secrets.token_urlsafe`），不存在或已刪除的編號回傳相同的「找不到」。
   >
   > 狀態：後端已完成（`app/drafts.py`、`POST /api/drafts`、`GET /api/drafts/{id}`）。前端已完成（2026/12/22，「自由文字報告」分頁 `web/report.js`）：輸入關鍵字 → 產生草稿與排隊顯示、每 1.5 秒輪詢 → `POST /api/report/compose` 組合完整報告（正常句在這一步加入）→ 醫師可直接修改 → `POST /api/report/check` 檢查 → 複製（CRLF）。勾選「附上肺癌勾選表」時，取「肺癌勾選表」分頁的勾選，由後端產生勾選表接在自由文字後面（修訂分期不附上，仍在該分頁另外複製）。
   >
   > 測試：排隊位置正確、先到先處理、超過 `DRAFT_MAX_QUEUED` 回報忙碌、排隊逾時與每種 LLMError 都轉成 `failed` 且保留規則部分、沒有查詢的工作被取消、取走後 60 秒內可再取一次且之後刪除、最多 10 分鐘刪除、錯誤與查詢回應不含報告內容（`SENTINEL_1234`）。

## 之後

- 請醫師試用（上線前約 15 分鐘，項目見 docs/spec.md「上線前試用」），依回饋修改。
- F9 由關鍵字預先勾選：已完成（2026/12/29，`app/prefill.py`，見 docs/decisions.md），規則待醫師確認。
- F10 修改紀錄。
