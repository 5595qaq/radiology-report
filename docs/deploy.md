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

### 安裝前先確認

- Mac mini 是 Apple Silicon（`uname -m` 顯示 `arm64`；更新包不支援 Intel），macOS 14 以上（Ollama 的需求）。
- 有 Mac mini 的管理員帳號；醫師電腦安裝憑證也需要系統管理員。
- 向 IT 確認：可用的連接埠（預設 8000）、Mac mini 的固定 IP、醫師電腦的 IP 或網段、能否設定自動登入。
- Mac mini 關閉自動睡眠（「系統設定 → 能源」）。
- 從 GitHub Release 下載更新包（儲存庫是私人的，要用有權限的帳號登入；在 Mac mini 上下載後記得登出）。

Mac mini 不能上網時，先在別台電腦準備好，用 USB 帶進來：更新包、Python 3.11 與 Ollama 的 macOS 安裝檔、mkcert 執行檔、模型（在別台電腦 `ollama pull` 後，複製整個 `~/.ollama/models` 到 Mac mini 的同一位置），以及本文件。

### 安裝步驟

1. 安裝 Python 3.11（python.org 的安裝檔，或 `uv python install 3.11`；小版本要與更新包相同），用 `python3.11 --version` 確認。再安裝 Ollama 並設定：
   - 下載模型：`ollama pull qwen3:8b`（目前暫用的基準模型；正式模型待 `docs/tasks.md` #13 比較後決定）
   - 上下文長度：在 Ollama 的設定畫面調到 8192 以上（8192 是暫定值）。記憶體小於 24GB 時預設只有 4096，太長的 prompt 前面會被截掉。
   - 關閉雲端功能：把 `~/.ollama/server.json` 的內容設為 `{"disable_ollama_cloud": true}`（檔案已有其他設定時保留，只加這一項），重新啟動 Ollama。
   - 只聽本機：不要設定 `OLLAMA_HOST`，也不要開啟任何對網路開放的選項。`lsof -nP -iTCP:11434 -sTCP:LISTEN` 應只顯示 `127.0.0.1`。
   - 登入時啟動：Ollama 安裝時會自動加入登入項目，在「系統設定」搜尋「登入項目」確認有開啟。
   - 確認：執行 `ollama run qwen3:8b "hi"` 後，用 `ollama ps` 看 `CONTEXT` 是否為設定的長度、`PROCESSOR` 是否為 `100% GPU`。
   - 模型閒置 5 分鐘會卸載，之後第一份草稿會比較慢。要常駐可執行 `launchctl setenv OLLAMA_KEEP_ALIVE -1` 再重新啟動 Ollama；重開機後要確認設定是否還在。
2. 建立資料夾：`mkdir -p ~/radiology-report/logs`
3. 解壓更新包到暫存位置，以 Python 3.11 執行其中的更新程式（`V` 換成實際版本；後面的步驟也會用到，請在同一個終端機視窗執行）：
   ```
   V=0.4.0
   cd ~/Downloads && unzip radiology-report-$V-darwin-arm64.zip
   python3.11 radiology-report-$V/src/deploy/update.py --bundle radiology-report-$V-darwin-arm64.zip
   ```
   瀏覽器若已自動解壓縮而找不到 zip，請重新下載並保留 zip 檔。首次安裝只安裝、不啟動，完成後可刪除暫存的解壓資料夾。
4. 建立 `~/radiology-report/env.sh`。`OLLAMA_MODEL`、`LLM_EXTRA_BODY` 沒設定，AI 寫句子的功能不能正常使用；`ALLOWED_CLIENTS` 沒設定，連得到的電腦都能使用，正式環境一定要設：
   ```
   export OLLAMA_URL=http://127.0.0.1:11434   # LLM 伺服器根網址，程式呼叫 /v1/chat/completions
   export OLLAMA_MODEL=qwen3:8b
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
   # 啟用 HTTPS 時（產生憑證見下方「連線網址與 HTTPS」）：
   # export SSL_CERTFILE="$HOME/radiology-report/certs/cert.pem" SSL_KEYFILE="$HOME/radiology-report/certs/key.pem"
   # 只允許這些電腦連線（逗號分隔，可寫單一 IP 或網段），換成醫師電腦的 IP；不設定則全部允許：
   export ALLOWED_CLIENTS="10.0.0.23, 10.0.5.0/24"
   ```
   `ALLOWED_CLIENTS` 的注意事項：
   - Mac mini 本機（`127.0.0.1`）一律允許；在 Mac mini 上請用 `http://127.0.0.1:8000` 開啟，若用它自己的院內 IP 開啟，也要把那個 IP 加入清單。
   - 醫師電腦的 IP 要固定（請 IT 在 DHCP 保留），或寫成整個網段（例如 `10.0.5.0/24`）。
   - 寫錯（例如 `10.0.0.300`、多打一個逗號）時拒絕所有外部連線，`app.log` 會記一行「允許連線的設定有誤」；改好後重啟服務。
   - 被拒絕的電腦會看到「沒有使用權限」與它自己的 IP，照那個 IP 加入清單即可。log 不記 IP。
   - 更新程式的健康檢查預設連 `127.0.0.1`，不受影響；若在 `env.sh` 用 `RR_HEALTH_URL` 改成院內 IP 或主機名稱，那個位址也要加入清單，否則更新後健康檢查會被拒絕而還原。
   - 前面若另外架反向代理（nginx 等），程式看到的是代理的位址，請改在代理限制。
   更新程式的健康檢查會跟著 `PORT` 與 `SSL_CERTFILE` 自動調整。
5. 設定 launchd（第二行把設定檔中的 `USERNAME` 換成目前的帳號名稱）：
   ```
   mkdir -p ~/Library/LaunchAgents
   sed "s/USERNAME/$(whoami)/g" ~/radiology-report/releases/$V/deploy/local.radiology-report.plist > ~/Library/LaunchAgents/local.radiology-report.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.radiology-report.plist
   curl http://127.0.0.1:8000/health
   ```
   看到 `{"status":"ok","version":"0.4.0"}`（版本號與安裝的相同）表示服務已啟動；剛啟動時連不上，等幾秒再試。
6. 照下面「連線網址與 HTTPS」設定名稱與憑證。完成前醫師電腦用 http 連線，內容在院內網路上是明文，只能輸入虛構資料。
7. 驗收：
   - 重開機一次，確認網頁打得開，而且 AI 能寫出異常句。
   - 從醫師電腦做一次「前端驗收」。
   - 執行速度測試，指令見 `bench/speed_test.py` 開頭的說明。
8. 此後更新都用 `update.command`。

注意：LaunchAgent 要在該帳號**登入後**才會啟動。Mac mini 重開機後若沒有人登入，服務不會執行；需設定自動登入，或改為 LaunchDaemon（需要管理員權限）。待院內 IT 確認。

## 連線網址與 HTTPS（院內 IT，一次）

醫師電腦用**名稱**開啟 Mac mini（例如 `https://radiology-mac.local:8000`），不要用 IP。Mac mini 的 IP 換了，名稱會自動指到新的 IP，憑證也不必重做。Mac mini 的 IP 仍建議請 IT 做 DHCP 保留，名稱查不到時可以用 IP 開啟。

### 1. 設定 Mac mini 的 `.local` 名稱（Bonjour，macOS 內建）

1. 到「系統設定 → 一般 → 共享」，在最下方「本機主機名稱」按「編輯」，改成好認的名稱，例如 `radiology-mac`（只用英文字母、數字和 `-`，不要空白或中文）。也可以在終端機執行：
   ```
   sudo scutil --set LocalHostName radiology-mac
   scutil --get LocalHostName        # 確認
   ```
   名稱要獨特（例如加上科別或院區），不要和院內其他 Mac 重複。網路上已有同名的裝置時，macOS 會自動改成 `radiology-mac-2` 之類而不通知，醫師的書籤和憑證就對不上了；重開機或換網路後若有問題，先用 `scutil --get LocalHostName` 確認名稱沒變。
2. 在**醫師電腦**測試：命令提示字元執行 `ping radiology-mac.local`，或用瀏覽器開 `http://radiology-mac.local:8000`。
   - 能開：之後都用這個名稱，跳到第 2 步。
   - 查不到名稱：`.local` 名稱只在同一個網段內有效，有些院內網路也會擋這類廣播。請 IT 在院內 DNS 加一筆名稱指向 Mac mini 的固定 IP（例如 `radiology-report.<院內網域>`），下面的憑證改用那個名稱；或者直接用 IP。

### 2. 產生 HTTPS 憑證（mkcert）

院內若有自己的憑證機構（CA），請 IT 用那個名稱發憑證，跳過這一步和第 3 步，直接把憑證路徑寫進 `env.sh`。沒有的話用 mkcert 自己做：

1. 在 Mac mini 安裝 mkcert（`brew install mkcert`）。Mac mini 不能連網時，在別台電腦下載 mkcert 的 macOS 執行檔（GitHub 上 FiloSottile/mkcert 的 Releases，Apple Silicon 選 `darwin-arm64`），用 USB 帶進來，再在終端機執行（檔名照實際下載的版本）：
   ```
   sudo mkdir -p /usr/local/bin
   sudo cp /Volumes/<USB 名稱>/mkcert-v1.4.4-darwin-arm64 /usr/local/bin/mkcert
   sudo chmod +x /usr/local/bin/mkcert
   sudo xattr -d com.apple.quarantine /usr/local/bin/mkcert   # 解除「無法驗證開發者」的封鎖；出現 No such xattr 可忽略
   mkcert -version                                            # 確認能執行
   ```
2. 產生憑證（第一次執行時 mkcert 會自動建立 CA）。憑證要包含醫師實際輸入的名稱；另外加上 Mac mini 的固定 IP，名稱查不到時用 IP 開啟也不會有警告。**不需要**在 Mac mini 執行 `mkcert -install`：那會讓 Mac mini 本身也信任這個 CA，而 Mac mini 本機用 `http://127.0.0.1:8000` 開啟即可：
   ```
   mkdir -p ~/radiology-report/certs && cd ~/radiology-report/certs
   mkcert -cert-file cert.pem -key-file key.pem radiology-mac.local <Mac mini IP> localhost 127.0.0.1
   chmod 600 key.pem
   ```
3. 在 `env.sh` 加入下面兩行，然後重啟服務（`launchctl kickstart -k gui/$(id -u)/local.radiology-report`）：
   ```
   export SSL_CERTFILE="$HOME/radiology-report/certs/cert.pem"
   export SSL_KEYFILE="$HOME/radiology-report/certs/key.pem"
   ```

### 3. 讓醫師電腦信任這個 CA（每台醫師電腦一次）

1. 在 Mac mini 執行 `mkcert -CAROOT`，找到那個資料夾裡的 **`rootCA.pem`**，複製到醫師電腦，改名為 `rootCA.crt`。
   - ⚠️ **只複製 `rootCA.pem`。同一個資料夾的 `rootCA-key.pem` 絕對不可以離開 Mac mini**：拿到它的人可以替任何網站做出醫師電腦會信任的憑證。
2. 在醫師電腦雙擊 `rootCA.crt` → 「安裝憑證」→ 存放位置選「本機電腦」（需要系統管理員）→「將所有憑證放入以下的存放區」→「受信任的根憑證授權單位」→ 完成。
3. 關掉瀏覽器全部視窗再打開，開 `https://radiology-mac.local:8000`：網址列沒有警告，表示完成。Chrome、Edge 使用 Windows 的憑證；Firefox 若仍顯示警告，需在 Firefox 的憑證設定另外匯入 `rootCA.crt`。

### 4. 之後的維護

- mkcert 做的憑證約兩年多到期（`openssl x509 -in ~/radiology-report/certs/cert.pem -noout -enddate` 查到期日）。到期前在 Mac mini 重做第 2 步的 `mkcert -cert-file …` 那一行並重啟服務即可；醫師電腦不必重新安裝 CA（CA 有效期約十年）。
- 改了 Mac mini 的名稱，或憑證裡寫的 IP 變了：同樣重做那一行並重啟。只用名稱開啟的話，IP 變了不影響。
- 新增醫師電腦：做第 3 步；有設 `ALLOWED_CLIENTS` 的話，也要把它的 IP 加入清單。

## 前端驗收（每次改前端後，在院內實際環境做一次）

自動測試只能確認程式邏輯；剪貼簿與報告系統的貼上行為要在實際電腦確認。

1. 從**醫師電腦**（不是 Mac mini 本機）的瀏覽器開啟 `http://<Mac mini 名稱>.local:8000`（或 `http://<Mac mini IP>:8000`），頁尾顯示版本號。
2. 勾選一份完整的勾選表（例如 RLL、Measurable 5.1、T4 不同葉結節、N2b、M1c1），右側即時出現預覽，字數顯示「字數 … / 4000」。
3. 按「複製」，顯示「已複製」；貼到**報告系統**，確認：
   - ■／□ 顯示正常、縮排不變；
   - 換行正確（每個選項一行，沒有多出空行或全部擠成一行）；
   - 貼上後的字數與畫面顯示相同或接近（報告系統的字數算法待確認）。
4. 只勾 M1c（不細分）：右側顯示錯誤、「複製」不能按。
5. 修訂分期：切到「修訂分期」，把剛貼進報告系統的勾選表整段複製回來貼上，按「讀入原勾選表」；改勾選、填討論會日期後複製，貼回報告系統確認修訂版在上、原版在下。
6. 若已設定 HTTPS，改用 `https://<Mac mini 名稱>.local:8000` 重做第 3 步（走瀏覽器的剪貼簿 API），網址列不應出現憑證警告。
7. 自由文字報告：在「自由文字報告」分頁貼上關鍵字範例（`docs/spec.md`「關鍵字輸入格式」），填 Comparison 欄位後按「產生草稿」，確認先出現排隊或產生中的狀態、完成後報告出現且可以複製；貼到**報告系統**確認換行正確、沒有多出空行，字數與畫面相同或接近。再到「肺癌勾選表」分頁勾一份完整的勾選表，回到自由文字分頁勾「附上肺癌勾選表」，複製貼上，確認勾選表接在 Impression 後面、■／□ 與縮排正常。

開發時可在 Dev Container 用 `python tests/browser_check.py` 自動跑一遍上述流程（含讀回剪貼簿比對 CRLF），但不能取代這裡的實機驗收。

## 疑難排解

- 服務狀態：`launchctl print gui/$(id -u)/local.radiology-report`
- 運作紀錄：`~/radiology-report/logs/app.log`（請求路由、狀態碼、耗時、錯誤類型與位置、LLM 結果與耗時、檢查統計；不含報告內容，見 `docs/spec.md`「Log」）。改位置可在 `env.sh` 設 `LOG_DIR`
- 伺服器訊息：`~/radiology-report/logs/server.log`（uvicorn 啟動與意外的 stderr）
- 手動重啟：`launchctl kickstart -k gui/$(id -u)/local.radiology-report`
- 「另一個視窗正在更新」但其實沒有：刪除 `~/radiology-report/.update.lock`
- 醫師電腦顯示「這台電腦沒有使用權限」：把畫面上顯示的 IP 加到 `env.sh` 的 `ALLOWED_CLIENTS`，再手動重啟。若所有電腦都被拒絕，看 `app.log` 是否有「允許連線的設定有誤」。
- 醫師電腦開不了 `<名稱>.local`，但用 IP 可以：名稱查不到，見「連線網址與 HTTPS」第 1 步（不同網段或網路擋了廣播，改用院內 DNS 名稱或 IP）。
- 原本能開的 `<名稱>.local` 突然開不了或出現憑證警告：在 Mac mini 執行 `scutil --get LocalHostName`，名稱若被改成 `…-2`，表示網路上有同名裝置。把同名的裝置改名後，再把 Mac mini 改回原名（見「連線網址與 HTTPS」第 1 步）。
- 瀏覽器顯示「你的連線不是私人連線」等憑證警告：
  - 這台醫師電腦還沒安裝 `rootCA.crt`（見第 3 步）。
  - 網址用的名稱或 IP 不在憑證裡（重做第 2 步，把它加進去）。
  - 憑證已到期（見第 4 步）。
  不要叫醫師按「繼續前往」略過警告。
- 「更新包與這台電腦不符」：Mac mini 的 CPU（Apple Silicon／Intel）或 Python 版本與更新包不同，請開發者產生對應的更新包。

## 遠端協助

若院內 IT 核准遠端連線（VPN、遠端桌面），開發者可直接執行上述 `update.command`，流程相同。
