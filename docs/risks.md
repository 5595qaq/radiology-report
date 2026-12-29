# 風險清單

影響「高」的風險要在第一版完成前有對策。每次與醫師討論後、或發現新風險時更新，透過 PR 修改。

| 風險 | 可能性 | 影響 | 對策 |
| --- | --- | --- | --- |
| 寬鬆輸入被規則放錯段落，或把目前仍有的病灶當成已切除 | 中 | 高 | 看不出來就提問或照原文印，不猜；只有醫師回答「已手術切除」才拿掉病灶；看不出部位的放 Others 並提醒；詞表待醫師確認（spec）；醫師審閱後才簽發 |
| 統一格式的正常句不是醫師原文，且沒輸入的部位自動印陰性結論，醫師沒看過該部位就貼上 | 中 | 高 | 上線前由醫師逐句確認（spec C 類）；全部沒輸入時提醒；報告檢查提醒與異常矛盾的正常句；醫師審閱後才簽發 |
| mkcert 的 CA 私鑰（`rootCA-key.pem`）外流：已安裝這個 CA 的醫師電腦會信任拿到私鑰的人做的任何網站憑證 | 低 | 高 | 私鑰只留在 Mac mini（`mkcert -CAROOT` 的資料夾），醫師電腦只安裝 `rootCA.pem`；Mac mini 本身不執行 `mkcert -install`，不信任這個 CA（`docs/deploy.md`「連線網址與 HTTPS」）；院內有 CA 時改用院內的憑證，不必安裝自建 CA |
| LLM 改變判讀的語氣而逐句比對抓不到：關鍵字以逗號拆成多項，`R/O infection, inflammation or metastasis` 被拆開後寫成「Rule out infection… Inflammation or metastasis is suggested」（反向測試 report_09）；`pneumonia` 寫成「Pneumonia is suspected」 | 中 | 中 | 比對只看大小、日期、部位與發現詞，不看語氣；醫師審閱時把關。R/O 等鑑別診斷已改為不拆項，並在 prompt 要求列為可能性；逐句比對新增不確定語氣的比對，加了或漏了 suspected、likely 等都會標示（2026/12/22）。肯定說法（consistent with）不比對，仍靠醫師審閱 |
| 正常句與異常描述矛盾（例如 Others 段寫淋巴結腫大，縱隔段仍印 No lymphadenopathy），醫師沒細看就貼上 | 高 | 高 | 報告檢查第 4 項提醒並指向該正常句；長期需醫師提供拆開的正常句，有異常時不印（spec 待醫師確認） |
| LLM 加入關鍵字沒有的發現 | 中 | 高 | 正常句由模板產生；異常句逐句比對關鍵字；醫師審閱後才簽發 |
| 分期計算錯誤 | 低 | 高 | 對分期表所有組合寫單元測試（`tests/staging_cases.csv`）；AJCC 改版時更新 |
| 病人資料外流 | 低 | 高 | 本機執行、不連外網、預設不保存；開發用資料先去識別化；GitHub 儲存庫設為私人；Claude Code 權限規則禁止讀寫 `data/raw/`（`.claude/settings.json`，擋不到腳本讀檔，未去識別化資料仍不放在開發電腦） |
| 報告內容經由 log 或錯誤訊息外流 | 中 | 高 | 依 spec「Log」只記運作狀況、不印 request body；以 `SENTINEL_1234` 測試把關（#14，`tests/test_logging.py` 逐一送出各 API，含 LLM 失敗與未預期例外）；例外只記類型與位置、不記訊息；請求只記路由樣板、不記網址與 query string；關閉 uvicorn 與 httpx 的網址紀錄；log 只存本機並輪替。剩餘風險：uvicorn 自己接到的例外（例如程式啟動失敗）會把完整 traceback 寫進不輪替的 `server.log`，新增程式或套件的 log 也可能帶出內容，加功能時要把新 API 加進測試的請求清單 |
| AI 開發時改掉測試答案或醫師原文 | 中 | 高 | `CLAUDE.md` 列出 AI 不得自行修改的檔案；PR 由另一人審查 |
| 醫師不習慣而不使用 | 中 | 高 | 盡早給醫師試用；輸入步驟不多於現在 |
| 輸出格式與報告系統不符 | 中 | 中 | 以勾選表純文字原文為準；輸出 CRLF；實際貼上報告系統測試；字數提醒 |
| 資料不足，難以評估效果 | 高 | 中 | 先用 20 份報告反向測試；記錄醫師的修改 |
| 需求靠轉達，回覆慢 | 高 | 中 | 每週固定 15 分鐘討論；問題先排好優先順序；不逐條等回覆，依 spec「待醫師確認」A／B／C 分類先用暫定或保守做法 |
| 暫定做法有錯但沒有人回報（醫師沒發現，或自己改掉而沒說），沒有回饋被當成沒有問題 | 中 | 高 | 可能影響正確性的項目用保守做法（報錯、留空、提醒）；沒有提醒又可能印錯分期或判讀的，上線前必須確認；上線前醫師試用一次；上線初期每週主動詢問「最常手動改哪裡」；醫師逐份審閱後才簽發 |
| 開發（Linux 容器）與正式環境（macOS）不一致，容器內通過、Mac mini 上失敗 | 中 | 中 | Dev Container 固定 Python 3.11；`requirements.txt` 鎖定版本；CI 在 PR 時加跑 macOS；換行由程式產生 |
| 醫師電腦以 http 開啟，複製按鈕失效或關鍵字明文傳輸 | 高 | 中 | Mac mini 設定 HTTPS；前端備用 `execCommand('copy')`；從另一台電腦實際測試（#8） |
| FastAPI 或 Ollama 被院內其他電腦存取 | 低 | 高 | Ollama 只聽 127.0.0.1；防火牆只允許醫師電腦 IP |
| 院內 IT 不允許開放連接埠或安裝憑證 | 中 | 中 | 盡早詢問 IT；不行時退回 http＋備用複製方式 |
| 兩人同時修改同一檔案造成衝突 | 中 | 中 | 依勾選表／自由文字兩條線分工；小步 PR、常合併 |
| 範圍一直擴大 | 中 | 中 | 第一版只做胸部 CT，新需求列入後續版本 |
| 多名醫師同時產生草稿，共用的 Ollama 排隊過久或逾時 | 中 | 中 | `app/llm.py` 以 Semaphore 限制同時生成數並設排隊與生成逾時；逾時改給只有規則部分的草稿；Mac mini 設 `OLLAMA_KEEP_ALIVE` 讓模型常駐；在 Mac mini 上以同時 2、3、5 個請求實測後調整 `LLM_MAX_CONCURRENT`／`OLLAMA_NUM_PARALLEL`；並實測生成逾時、後端中斷連線後 Ollama 是否停止生成（若不停止，實際同時生成數會超過上限；2026/12/21 在 Windows＋NVIDIA 的 Ollama 0.40.25 容器實測：中斷連線後 log 顯示 `cancel task`、下一個請求 0.3 秒即回應，確實停止；Mac mini 的 MLX 引擎仍待實測）。#16 起草稿改為非同步排隊（`app/drafts.py`），醫師看得到排隊位置，排隊上限 `DRAFT_MAX_WAIT`／`DRAFT_MAX_QUEUED`，`LLM_REQUEST_TIMEOUT` 要涵蓋模型冷啟動時間 |
| 更新後新版無法啟動，醫師無法使用 | 低 | 高 | 新版先在獨立資料夾安裝並跑測試；切換後健康檢查失敗自動回滾；`rollback.command` 手動退回；建議在無人使用時更新 |
| 更新包與 Mac mini 不符（CPU 架構、Python 版本） | 中 | 中 | 更新包記錄平台，`update.py` 安裝前比對並拒絕；`release.yml` 的 runner 要與 Mac mini 相同（Apple Silicon／Intel 待確認） |
| Mac mini 重開機後沒有登入，LaunchAgent 不啟動 | 中 | 中 | 請院內 IT 設定自動登入，或改用 LaunchDaemon（見 `docs/deploy.md`） |
| 各家「OpenAI 相容」伺服器行為不一致：`json_schema` 支援程度、錯誤格式、中斷連線後是否停止生成；Ollama 的 `/v1` 無法在請求中設定上下文長度（`num_ctx`），few-shot prompt 超過預設長度時前面的內容會被截掉 | 中 | 中 | 程式一律自行驗證 JSON 與欄位，並逐句比對關鍵字（規則 2）；Mac mini 以 Ollama 的伺服器環境變數 `OLLAMA_CONTEXT_LENGTH` 設定上下文長度；換推論伺服器時重跑 `pytest -m llm` 與併發實測 |
| LLM 伺服器移到另一台主機（例如 GB10）時，prompt（含關鍵字）以 http 明文經過院內網路，且違反「Ollama 只聽 127.0.0.1」 | 低 | 高 | 目前架構 A 不分機；要分機時先新增決策：LLM 伺服器加認證並只走 https（`app/llm.py` 在設定 `LLM_API_KEY` 時拒絕對非本機用 http），防火牆只允許後端主機 |
| 逐句比對的詞表不完整：LLM 用了詞表以外的部位或發現（例如少見的解剖名詞、同義詞）時不會被標示；詞表太寬則醫師常看到誤報而忽略標示 | 中 | 高 | 標示只是輔助，醫師簽發前一定審閱；詞表與範例請醫師確認（spec 待確認）；醫師回報漏標或誤報時補進詞表並加測試；#13 統計被標示的句數 |
| Mac mini 效能不足 | 低 | 中 | 4-bit 量化；必要時改用 3–4B 模型；規則部分不依賴 LLM |
