# 胸部 CT 報告草稿產生系統

放射科醫師輸入「關鍵字＋勾選」，系統產生胸部 CT 報告草稿（自由文字的 FINDINGS／IMPRESSION，以及肺癌勾選表），醫師審閱後複製貼回院內報告系統。系統只產生草稿，不判讀影像、不自動簽發。

完整需求見 `docs/spec.md`；實作順序見 `docs/tasks.md`；已定案的決策見 `docs/decisions.md`，風險見 `docs/risks.md`。動工前先讀這四份，不要推翻 `decisions.md` 裡的決定。

## 技術架構

- 後端：Python 3.11+、FastAPI、Pydantic
- 模板：`config/formats/*.yaml`（格式 A–E）＋ Jinja2
- LLM：本機 Ollama（7–8B，4-bit），由後端以 HTTP 呼叫，要求 JSON 格式輸出
- 前端：`web/` 內的單頁 HTML + JavaScript，由 FastAPI 提供
- 測試：pytest
- 部署（架構 A）：FastAPI 與 Ollama 都在院內 Mac mini 上直接執行（不用容器）；醫師電腦只用瀏覽器開啟。Ollama 只聽 `127.0.0.1`，不對院內網路開放。詳見 `docs/spec.md`「部署架構」
- 開發環境：VS Code Dev Container（`.devcontainer/`，Python 3.11）；Ollama 裝在主機上，容器經由 `OLLAMA_URL`（預設 `http://host.docker.internal:11434`）呼叫。程式一律從環境變數 `OLLAMA_URL` 讀取位址，不寫死

## 資料夾結構

```
app/            後端程式（api、staging、lung_form、formats、checks、llm）
web/            前端
config/         格式設定檔與檢查規則（醫師原文，勿任意改寫）
data/templates/ 肺癌勾選表原文模板
data/samples/   去識別化的醫師報告範例（測試用）
tests/          測試
docs/           規格與任務
```

## 必須遵守的規則

1. **分期、勾選表、正常句、一致性檢查一律用規則實作，不可交給 LLM。** LLM 只負責：把異常關鍵字寫成完整句子、整理多項異常的 Impression。
2. **LLM 不得加入關鍵字沒有的部位、大小、日期或發現。** LLM 輸出後必須用程式逐句比對關鍵字，對不上就標示給醫師。
3. **輸出格式要和報告系統逐字一致**：
   - 勾選表以 `data/templates/lung_form.txt` 為準，勾選用 `■`、未勾用 `□`，未勾的選項也要印出，縮排不可改。
   - 換行用 CRLF（`\r\n`），因為醫師提供的原文是 CRLF。git 內的檔案一律存成 LF（`.gitattributes`），所以讀檔後要由程式把輸出轉成 `\r\n`，不可依賴檔案本身的換行；測試比對範例檔時也先把範例換行轉成 `\r\n`。
   - 一份報告上限 4000 字，超過要提醒。
4. **`config/` 內的句子是醫師原文**，不要自行潤飾或修正文法；有疑問寫進 `docs/spec.md` 的待確認清單。
5. **不得連外網、不得把報告內容寫入 log 或檔案**（除非是使用者明確要求的去識別化修改紀錄）。
6. 分期依 AJCC／IASLC 第 9 版；資訊不足（Tx、T0、NX、M 未選、N2 或 M1c 未細分）時回傳錯誤訊息，不要猜。
7. 先寫測試再寫程式。每完成一個功能就跑 `pytest`，全部通過才進下一項。
8. 需要 Ollama 的測試要加 `@pytest.mark.llm`。CI（GitHub Actions）只跑 `pytest -m "not llm"`，LLM 測試在 Mac mini 上用 `pytest -m llm` 手動跑。

## 常用指令

```
pip install -r requirements.txt
pytest
uvicorn app.main:app --reload
```

## 開發流程（每個任務都照這個順序）

| 步驟 | 誰做 | 內容 |
| --- | --- | --- |
| 1 | 人 | 從 `docs/tasks.md` 挑一個任務，開 branch：`git checkout -b feat/<任務名>` |
| 2 | AI | 先寫測試，再寫程式，本機跑 `pytest` 通過 |
| 3 | AI | 開 PR 前一定要做 code review：對 `main` 的差異跑 `/code-review`，修正找到的問題後重跑 `pytest`；沒做 code review 不得開 PR。改到下方「需要安全檢查的範圍」時，另外跑 `/security-review` |
| 4 | AI | commit 並 push，開 PR，在描述寫明 code review（與 security review，有跑時）的結果（發現什麼、怎麼修、哪些不修及原因）；GitHub Actions 自動跑測試 |
| 5 | 人 | 審查改了哪些檔案（`git diff main`），確認沒動到下方「AI 不得自行修改」的檔案 |
| 6 | 人 | CI 綠燈且審查通過，才合併回 main |

分工：寫程式、寫單元測試、修 CI 錯誤交給 AI；需求與優先順序、測試的正確答案、審查與合併、資料隱私由人負責；醫學內容由醫師確認。

### 需要安全檢查的範圍

PR 改到以下任何一項時，開 PR 前除了 `/code-review` 還要跑 `/security-review`：

- 網路與連線：`app/access.py`、`app/main.py` 的 middleware、HTTPS 設定
- log 與錯誤訊息：`app/logs.py`，或新增、修改任何 log
- API 的輸入處理：新增或修改 `app/api.py` 的端點
- 安裝與更新：`deploy/`
- 套件：`requirements.txt` 新增或升級套件
- 寫入檔案或呼叫外部服務的程式

只改文件、說明文字、句子比對規則或測試的 PR 不必跑。發版前（改 `VERSION` 的 PR）對上一版 tag 到 main 的全部差異跑一次 `/security-review`，結果寫在發版 PR 的描述。

### AI 不得自行修改（除非人明確要求）

- `config/`：醫師原文的正常句與規則
- `data/`：模板與樣本
- `tests/staging_cases.csv` 與其他測試的預期答案：測試沒過要改程式，不是改答案
- `docs/spec.md` 的需求內容：發現規格有問題，寫進「待醫師確認」並告知人
- 不要直接 commit 到 main，也不要自行合併

### 決策與風險的維護

- 做了技術決定（換套件、改架構、改資料格式），在 `docs/decisions.md` 最上面新增一列，和程式碼放在同一個 PR。
- 推翻舊決定時新增一列並寫明取代哪一項，不刪除舊列。
- 發現新風險時更新 `docs/risks.md`。
