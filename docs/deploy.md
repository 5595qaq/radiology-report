# 安裝與更新（Mac mini）

本文件分三部分：開發者如何**發版**、院內聯絡人如何**更新與退回**、第一次的**首次安裝**。
部署架構見 `docs/spec.md`「部署架構」。

## 運作方式

```
~/radiology-report/
  state.json          目前版本與上一版，例如 {"current": "0.2.0", "previous": "0.1.0"}
  run.sh              launchd 執行它；它讀 state.json，啟動 releases/<current>
  update.command      雙擊更新
  rollback.command    雙擊退回上一版
  env.sh              本機設定（自己建立，不會被更新覆蓋）
  logs/app.log        程式的運作紀錄（每天午夜輪替，預設保留 30 天，可用 `LOG_RETENTION_DAYS` 調整：app.log.2026-12-21 …）
  logs/server.log     uvicorn 啟動訊息與 stderr（launchd 寫入，不輪替）
  releases/0.1.0/  releases/0.2.0/   每版一個資料夾，最多保留 3 版
```

更新程式（`deploy/update.py`）的步驟：

1. 檢查更新包：版本號、與本機的 Python 版本／平台／CPU 是否相符；不可比目前版本舊。查詢 `/health/drafts`（只接受本機連線；若日後在 Mac mini 前面加反向代理，代理要轉送用戶端 IP 或擋掉這個路徑，否則所有連線都會被當成本機），有草稿正在排隊、產生或等醫師取走時先提醒（重啟會中斷它們）；安裝與自我測試後、切換版本前再查一次，有草稿時再問一次，回答 `n` 會取消更新、服務不受影響。
2. 解壓到 `releases/<新版>`，建立虛擬環境，從更新包內的套件離線安裝（不需要網路）。
3. 在新版資料夾跑 `pytest -m "not llm"`。
4. 以上任何一步失敗：刪除新版資料夾，**服務完全不受影響**。
5. 切換 `state.json`、重啟服務，等 `/health` 回報新版本號。
6. 新版沒有回應：**自動切回舊版並重啟**，畫面顯示結果。
7. 成功後顯示 `CHANGELOG.md` 中這一版的變更。

## 發版（開發者）

1. 在功能分支修改 `VERSION`（如 `0.2.0`），並在 `CHANGELOG.md` 最上面新增 `## 0.2.0`，用醫師看得懂的話寫變更。跟著 PR 合併到 main。
2. 由人在 main 上打 tag 並推送：
   ```
   git checkout main && git pull
   git tag v0.2.0 && git push origin v0.2.0
   ```
3. GitHub Actions（`release.yml`）會在 macOS 上跑測試、產生 `radiology-report-0.2.0-darwin-arm64.zip`，建立 GitHub Release。
4. 從 Release 頁面下載 zip，交給院內聯絡人（USB 或院內允許的傳檔方式），或讓 Mac mini 線上下載（見下）。

版本號規則：`主版.次版.修正`。只修錯字或小錯 → 修正 +1；新功能 → 次版 +1。

## 更新（院內聯絡人）

**USB／下載的更新包（不需要網路）**

1. 把 `radiology-report-x.y.z-darwin-arm64.zip` 放到「下載項目」或桌面，或直接插入存有該檔的 USB 隨身碟（不要解壓縮）。
2. 雙擊 `~/radiology-report/update.command`，確認版本後輸入 `y`。
3. 看到 `✅ 已更新到 x.y.z 版` 即完成；看到 `❌` 請把畫面拍照傳給開發者。

建議在沒有醫師使用時更新（重啟期間約有十幾秒無法使用）。草稿只存在記憶體，重啟會中斷正在排隊或產生的草稿；更新與退回前若看到「⚠️ 目前有 N 份草稿正在排隊、產生或等醫師取走」，請輸入 `n` 稍後再試（只有數量，不含內容）。

**線上更新（Mac mini 能連 GitHub 時才可用，待院內 IT 確認）**

Mac mini 需安裝 `gh` 並以只能讀取此 repo 的權杖登入。在「終端機」執行：

```
~/radiology-report/update.command --online          # 最新版
~/radiology-report/update.command --online 0.2.0    # 指定版本
```

**退回上一版**：雙擊 `~/radiology-report/rollback.command`。只能退一版；退回後要再回到新版，重新執行更新即可。

## 首次安裝（開發者或院內 IT，一次）

1. 安裝 Python 3.11（python.org 的安裝檔，或 `uv python install 3.11`）與 Ollama，下載模型。Python 的小版本要與更新包相同（3.11）。
2. 建立資料夾：`mkdir -p ~/radiology-report/logs`
3. 解壓更新包到暫存位置，以 Python 3.11 執行其中的更新程式：
   ```
   cd ~/Downloads && unzip radiology-report-0.1.0-darwin-arm64.zip
   python3.11 radiology-report-0.1.0/src/deploy/update.py --bundle radiology-report-0.1.0-darwin-arm64.zip
   ```
   首次安裝只安裝、不啟動，完成後可刪除暫存的解壓資料夾。
4. （選用）建立 `~/radiology-report/env.sh`：
   ```
   export OLLAMA_URL=http://127.0.0.1:11434   # LLM 伺服器根網址，程式呼叫 /v1/chat/completions
   export OLLAMA_MODEL=<模型名稱>
   # LLM 伺服器需要金鑰時（例如 vLLM --api-key）；伺服器不在本機時 OLLAMA_URL 必須是 https：
   # export LLM_API_KEY=...
   # 生成的隨機程度，預設 0（最穩定）：
   # export LLM_TEMPERATURE=0
   # 關閉思考模式（Qwen3 等模型需要）。JSON 物件，原樣加進請求；欄位依伺服器而定：
   #   Ollama（0.40.25 實測）：reasoning_effort 設 none 才有效；think、chat_template_kwargs 在 /v1 沒有作用
   export LLM_EXTRA_BODY='{"reasoning_effort": "none"}'
   #   llama.cpp／vLLM：export LLM_EXTRA_BODY='{"chat_template_kwargs": {"enable_thinking": false}}'（未實測）
   # 輸出上限（tokens），預設 4096：
   # export LLM_MAX_TOKENS=4096
   # 非同步產生草稿：排隊最久幾秒（預設 300）、最多幾份排隊（預設 20）；設定有誤時用預設值並在 app.log 提醒：
   # export DRAFT_MAX_WAIT=300
   # export DRAFT_MAX_QUEUED=20
   # log 保留天數（1–3650），預設 30；設定有誤時用 30 天並在 app.log 提醒：
   # export LOG_RETENTION_DAYS=30
   export PORT=8000
   # 啟用 HTTPS 時：
   # export SSL_CERTFILE=/path/cert.pem SSL_KEYFILE=/path/key.pem
   # 只允許這些電腦連線（逗號分隔，可寫單一 IP 或網段）；不設定則全部允許：
   # export ALLOWED_CLIENTS="10.0.0.23, 10.0.5.0/24"
   ```
   `ALLOWED_CLIENTS` 的注意事項：
   - Mac mini 本機（`127.0.0.1`）一律允許；在 Mac mini 上請用 `http://127.0.0.1:8000` 開啟，若用它自己的院內 IP 開啟，也要把那個 IP 加入清單。
   - 醫師電腦的 IP 要固定（請 IT 在 DHCP 保留），或寫成整個網段（例如 `10.0.5.0/24`）。
   - 寫錯（例如 `10.0.0.300`、多打一個逗號）時拒絕所有外部連線，`app.log` 會記一行「允許連線的設定有誤」；改好後重啟服務。
   - 被拒絕的電腦會看到「沒有使用權限」與它自己的 IP，照那個 IP 加入清單即可。log 不記 IP。
   - 更新程式的健康檢查預設連 `127.0.0.1`，不受影響；若在 `env.sh` 用 `RR_HEALTH_URL` 改成院內 IP 或主機名稱，那個位址也要加入清單，否則更新後健康檢查會被拒絕而還原。
   - 前面若另外架反向代理（nginx 等），程式看到的是代理的位址，請改在代理限制。
   更新程式的健康檢查會跟著 `PORT` 與 `SSL_CERTFILE` 自動調整。
5. 設定 launchd：把 `releases/0.1.0/deploy/local.radiology-report.plist` 中的 `USERNAME` 換成帳號名稱，複製到 `~/Library/LaunchAgents/`，然後
   ```
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.radiology-report.plist
   curl http://127.0.0.1:8000/health
   ```
   看到 `{"status":"ok","version":"0.1.0"}` 即完成。
6. 此後更新都用 `update.command`。

注意：LaunchAgent 要在該帳號**登入後**才會啟動。Mac mini 重開機後若沒有人登入，服務不會執行；需設定自動登入，或改為 LaunchDaemon（需要管理員權限）。待院內 IT 確認。

## 前端驗收（每次改前端後，在院內實際環境做一次）

自動測試只能確認程式邏輯；剪貼簿與報告系統的貼上行為要在實際電腦確認。

1. 從**醫師電腦**（不是 Mac mini 本機）的瀏覽器開啟 `http://<Mac mini IP>:8000`，頁尾顯示版本號。
2. 勾選一份完整的勾選表（例如 RLL、Measurable 5.1、T4 不同葉結節、N2b、M1c1），右側即時出現預覽，字數顯示「字數 … / 4000」。
3. 按「複製」，顯示「已複製」；貼到**報告系統**，確認：
   - ■／□ 顯示正常、縮排不變；
   - 換行正確（每個選項一行，沒有多出空行或全部擠成一行）；
   - 貼上後的字數與畫面顯示相同或接近（報告系統的字數算法待確認）。
4. 只勾 M1c（不細分）：右側顯示錯誤、「複製」不能按。
5. 修訂分期：切到「修訂分期」，把剛貼進報告系統的勾選表整段複製回來貼上，按「讀入原勾選表」；改勾選、填討論會日期後複製，貼回報告系統確認修訂版在上、原版在下。
6. 若已設定 HTTPS，改用 `https://<Mac mini IP>:8000` 重做第 3 步（走瀏覽器的剪貼簿 API）。
7. 自由文字報告：在「自由文字報告」分頁貼上關鍵字範例（`docs/spec.md`「關鍵字輸入格式」），填 Comparison 欄位後按「產生草稿」，確認先出現排隊或產生中的狀態、完成後報告出現且可以複製；貼到**報告系統**確認換行正確、沒有多出空行，字數與畫面相同或接近。再到「肺癌勾選表」分頁勾一份完整的勾選表，回到自由文字分頁勾「附上肺癌勾選表」，複製貼上，確認勾選表接在 Impression 後面、■／□ 與縮排正常。

開發時可在 Dev Container 用 `python tests/browser_check.py` 自動跑一遍上述流程（含讀回剪貼簿比對 CRLF），但不能取代這裡的實機驗收。

## 疑難排解

- 服務狀態：`launchctl print gui/$(id -u)/local.radiology-report`
- 運作紀錄：`~/radiology-report/logs/app.log`（請求路由、狀態碼、耗時、錯誤類型與位置、LLM 結果與耗時、檢查統計；不含報告內容，見 `docs/spec.md`「Log」）。改位置可在 `env.sh` 設 `LOG_DIR`
- 伺服器訊息：`~/radiology-report/logs/server.log`（uvicorn 啟動與意外的 stderr）
- 手動重啟：`launchctl kickstart -k gui/$(id -u)/local.radiology-report`
- 「另一個視窗正在更新」但其實沒有：刪除 `~/radiology-report/.update.lock`
- 醫師電腦顯示「這台電腦沒有使用權限」：把畫面上顯示的 IP 加到 `env.sh` 的 `ALLOWED_CLIENTS`，再手動重啟。若所有電腦都被拒絕，看 `app.log` 是否有「允許連線的設定有誤」。
- 「更新包與這台電腦不符」：Mac mini 的 CPU（Apple Silicon／Intel）或 Python 版本與更新包不同，請開發者產生對應的更新包。

## 遠端協助

若院內 IT 核准遠端連線（VPN、遠端桌面），開發者可直接執行上述 `update.command`，流程相同。
