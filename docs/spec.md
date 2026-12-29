# 需求規格（開發用精簡版）

完整版（含分析過程、決策紀錄、風險清單）在 Claude 文件「影像報告自動產生：示範模板與規格確認」。本檔只保留開發需要的內容。

## 目標

減少醫師撰寫胸部 CT 報告的時間，並避免套用模板時漏改造成的前後不一致。報告一律由醫師審閱後簽發。

## 範圍

第一版只做胸部 CT（含／不含顯影）。不做：其他部位、MRI、影像判讀、串接報告系統（改用複製貼上）、自動簽發、模型微調。

## 報告格式（醫師依臨床情境選擇）

| 格式 | 臨床情境 | 設定檔 |
| --- | --- | --- |
| A | 肺癌追蹤（含術後） | `config/formats/A.yaml` |
| B | 非肺癌的癌症追蹤（含術後） | `config/formats/B.yaml` |
| C | GGO 追蹤 | `config/formats/C.yaml` |
| D | 結節（非 GGO）追蹤 | `config/formats/D.yaml` |
| E | 自由格式（多處異常） | `config/formats/E.yaml` |

規則：
- 沒輸入的段落套用該格式的正常句（逐字）。
- 有異常的肺葉在 A、C 格式中各自成一段，放在 Findings 最前面。
- Impression：把異常逐條編號重寫，最重要的放第一條。

## 關鍵字輸入格式

```
格式: A
CMP: 2023/12/18
RUL: post-op thickening + stitches, stable
LLL: part solid nodule 16.3mm, prev 35mm, response
other: internal fixation plate, L clavicle
rec: biopsy or imaging 3m
```

| 寫法 | 意思 |
| --- | --- |
| `格式:` | A–E |
| `CMP:` | 比較的舊片日期，輸出統一為 YYYY/MM/DD |
| `RUL:`、`LLL:`… | 異常所在肺葉 |
| `prev 35mm` | 舊片大小 |
| `rec:` | 建議與追蹤時間 |

## 肺癌勾選表

- 高度懷疑肺癌時，附在自由文字後面。原文模板：`data/templates/lung_form.txt`（佔位符：`{imaging_date}`、`{size_cm}`、`{tnm}`）。
- 範例：`data/samples/lung_form/`。
- IMP 由勾選結果自動帶入 T／N／M，並加上總分期。建議句型（待醫師確認）：
  `Lung cancer, preliminary imaging staging T4N2bM1c1, stage IVB (AJCC 9th edition).`
- 修訂分期（胸腔聯合討論會後）：修訂版放上面，標題加註 `( revised staging after {date} chest conf meeting)`，原版保留在下面。取消的選項要印成 `□`（現有範例中被直接刪掉方框，是要避免的錯誤）。

## 總分期（AJCC／IASLC 第 9 版）

- M1a、M1b → IVA；M1c1、M1c2 → IVB（不看 T、N）。
- M0 時：

| T \ N | N0 | N1 | N2a | N2b | N3 |
| --- | --- | --- | --- | --- | --- |
| T1mi、T1a | IA1 | IIA | IIB | IIIA | IIIB |
| T1b | IA2 | IIA | IIB | IIIA | IIIB |
| T1c | IA3 | IIA | IIB | IIIA | IIIB |
| T2a | IB | IIB | IIIA | IIIB | IIIB |
| T2b | IIA | IIB | IIIA | IIIB | IIIB |
| T3 | IIB | IIIA | IIIA | IIIB | IIIC |
| T4 | IIIA | IIIA | IIIB | IIIB | IIIC |

- Tis N0 M0 → 0；TX N0 M0 → Occult carcinoma。
- 其他資訊不足的情況回傳錯誤。完整測試案例：`tests/staging_cases.csv`。
- T 分期取所有勾選條件中最高者（例如 5.1 cm 為 T3，另勾 T4 條件 → T4）。
- 依大小建議 T 類別時（T1a ≤1、T1b >1–2、T1c >2–3、T2a >3–4、T2b >4–5、T3 >5–7、T4 >7 cm），與勾選不符只提醒，不自動改。

## 一致性檢查（F6）

產生或貼入報告後檢查下列項目，有出入就標示：

1. Findings 與 Impression 的肺葉、大小、日期一致
2. 左右側一致
3. 段落標題的肺葉與內容一致
4. 同一病灶前後描述一致（例如 suspicious meta 與 indeterminate）
5. 勾選表 Location 與 Findings 的肺葉一致
6. 勾選的 N 分期在文字中有淋巴結描述
7. M1c 已細分為 M1c1／M1c2
8. IMP 的 T／N／M 與勾選一致
9. 肺葉縮寫有效（見 `config/checks.yaml`）

現有範例中可用來驗證的錯誤：report_01、08、11、14、19（見 `data/samples/free_text/`）、`lung_form/example_with_free_text.txt`。

## 功能需求

| 編號 | 功能 | 驗收標準 | 優先 |
| --- | --- | --- | --- |
| F1 | 選格式並產生正常段落 | 未輸入的段落與設定檔正常句逐字相同 | 必要 |
| F2 | 異常關鍵字寫成句子（LLM） | 每句對得回一個關鍵字；不出現關鍵字以外的部位、大小、日期 | 必要 |
| F3 | 產生 Impression | 每個異常都出現；部位、大小、日期與 Findings 相同 | 必要 |
| F4 | 輸出肺癌勾選表 | 與 `lung_form.txt` 逐字一致（含 ■□、縮排、CRLF） | 必要 |
| F5 | T／N／M 與總分期 | `tests/staging_cases.csv` 全部通過 | 必要 |
| F6 | 一致性檢查 | 上述範例錯誤全部能偵測 | 必要 |
| F7 | 拼字與日期格式 | 日期統一為 YYYY/MM/DD；`checks.yaml` 錯字可偵測 | 重要 |
| F8 | 字數提醒 | 超過 4000 字提醒 | 重要 |
| F9 | 由關鍵字預先勾選 | 部位、大小、轉移自動預勾，醫師可改 | 加分 |
| F10 | 記錄醫師修改 | 去識別化後保存修改前後 | 加分 |
| F11 | 修訂分期 | 複製原勾選表修改；加註修訂日期與來源；取消項印 □；重新產生 IMP 與總分期 | 重要 |

功能編號與優先順序可能依醫師意見調整。（醫師先前提到的「F1–F4」是誤說，不必處理。）

## 部署架構（架構 A）

```
醫師電腦（瀏覽器）──院內網路──▶ Mac mini：FastAPI ──127.0.0.1──▶ Ollama
```

- Mac mini 執行 FastAPI 與 Ollama，直接安裝在 macOS 上，不使用容器（容器在 Mac 上用不到 GPU；省去 Docker Desktop 的記憶體與授權問題）。
- 醫師電腦不安裝任何程式，只用瀏覽器開啟 Mac mini 上的網頁。
- Ollama 只聽 `127.0.0.1`，不對院內網路開放（Ollama 沒有帳號密碼）。
- FastAPI 對院內網路開放一個連接埠，以 Mac mini 防火牆限制只有醫師電腦的 IP 可連線。
- 複製按鈕：瀏覽器的剪貼簿 API（`navigator.clipboard`）只在 HTTPS 或 `localhost` 下可用。從醫師電腦以 `http://<Mac mini IP>` 開啟時會失效，因此：
  - 優先在 Mac mini 設定 HTTPS（自簽憑證或院內憑證），也讓關鍵字在院內網路上加密傳輸；
  - 前端必須有備用方案（`document.execCommand('copy')`），HTTPS 未設定時仍能複製。
- Python 版本與套件：Mac mini 以 `uv` 或 `pyenv` 安裝 Python 3.11 並使用 venv；`requirements.txt` 鎖定版本。
- 開機自動啟動以 macOS `launchd` 設定；安裝與更新步驟待專案骨架完成後寫入 `docs/deploy.md`。

開發環境：兩位開發者使用 VS Code Dev Container（`.devcontainer/`）；Ollama 裝在開發電腦主機上，容器經由環境變數 `OLLAMA_URL` 呼叫。程式一律從 `OLLAMA_URL` 讀取 Ollama 位址（Mac mini 上設為 `http://127.0.0.1:11434`）。CI 在 Ubuntu 與 macOS 各跑一次，以發現開發（Linux）與正式環境（macOS）的差異。

待院內 IT 確認：
- 兩台電腦是否在同一網段、Mac mini 能否開放一個連接埠
- 能否在 Mac mini 安裝 HTTPS 憑證（院內是否有憑證可用）
- 醫師電腦的作業系統、瀏覽器種類與版本
- Mac mini 能否連到 GitHub（決定是否可用線上更新；不能則用 USB 更新包，見 `docs/deploy.md`）
- 是否允許開發者遠端連線（VPN、遠端桌面）協助更新
- Mac mini 的晶片是 Apple Silicon 還是 Intel（決定更新包的建置平台）
- Mac mini 能否設定自動登入；不能則服務需改為 LaunchDaemon（需管理員權限）
- 由誰執行更新（醫師本人或院內 IT）

## 換行

- git 內的文字檔一律存成 LF（`.gitattributes`：`* text=auto eol=lf`），Windows、Dev Container、CI、Mac mini 取出的檔案都相同。
- 報告與勾選表輸出的 CRLF 由程式產生：讀入模板後先把換行正規化，輸出時一律以 `\r\n` 連接，不依賴檔案本身的換行。
- 測試比對範例檔（如 `data/samples/lung_form/`）時，先把範例換行轉成 `\r\n` 再逐字比對。

## 資料儲存

- 不使用資料庫。報告的正本在院內報告系統；本系統每次請求即時產生草稿，不保存輸入與輸出。
- 格式、正常句、檢查規則放在 `config/`，由 git 管理版本。
- F11 修訂分期所需的原勾選結果，由醫師貼回原勾選表後解析 ■□ 取得，或只暫存在瀏覽器分頁記憶體中（關閉即消失），不存在伺服器。
- F10 若要實作，以本機 SQLite 保存去識別化的修改前後，不使用 PostgreSQL；動工前須先確定去識別化方式與保存期限。
  - 理由：資料量小（每日數十至數百筆）、單機單一程式寫入；SQLite 免安裝、不開網路連接埠、備份即複製檔案，CI 與兩人本機不需另裝資料庫服務。
  - SQLite 檔案放在 repo 之外並列入 `.gitignore`；開啟 WAL 模式（`PRAGMA journal_mode=WAL`）。
  - 經由一層存取介面（SQLAlchemy 或 repository 類別）操作資料庫，日後若需更換資料庫只改這一層。
  - 出現下列需求時再評估 PostgreSQL：多台後端共用資料、醫師帳號與角色權限、串接院內資料庫或稽核系統、大量統計分析。

## Log

只記錄系統運作狀況，不記錄報告內容（CLAUDE.md 規則 5）。

可記錄：
- 請求：時間、API 路徑、狀態碼、耗時
- 錯誤：例外類型、發生的模組、stack trace（不含變數內容）
- LLM：Ollama 是否回應、耗時、模型名稱、JSON 是否解析成功
- 檢查結果統計：只記類別與數量，例如「關鍵字比對失敗 2 句」「分期錯誤：N2 未細分」
- 版本：程式版本、設定檔版本、所選格式（A–E）

不可記錄：
- 醫師輸入的關鍵字、勾選內容
- 產生的草稿、LLM 的 prompt 與回應全文
- 任何病人資料（檢查單號、日期、病灶大小等）；錯誤訊息寫「T 類別與大小不符」，不寫「3.2 cm 判成 T1c」

實作要求：
- 不印出 request body；例外處理不得把輸入物件寫入 log。
- 以測試把關：送出含標記字串（如 `SENTINEL_1234`）的輸入，確認 log 中找不到該字串。
- log 只存在 Mac mini 本機，不送往外部服務；檔案輪替，預設保留 30 天。
- 需要看內容才能除錯時，用 `data/samples/` 的去識別化範例在本機重現，不從正式環境的 log 取得。

## 待醫師確認

醫師回覆時間有限，不逐條等回覆（見 `docs/decisions.md` 2026/12/23）。每一項依「預設做法錯了，醫師看不看得出來」分成三類；A、B 用目前的暫定做法上線，有回饋再改。一條含多個問題時，依其中最需要小心的部分歸類。新的疑問也照這個分類加入。

### A. 暫定做法，待試用回饋

錯了醫師審閱時看得出來（版面、寫法、順序），或只影響操作與等待時間。

- 格式與段落結構是否一一對應（report_05、07、10、13 的分類）
- 系統能否依開單資訊自動預選格式
- 標準句可否順便修正文法
- 修訂標題的討論會日期：依範例印 `MM/DD`（例如 `11/12`），輸入用 YYYY/MM/DD；是否要印年份
- 原勾選表「6. Other findings:」下有文字時，修訂版是否照抄（目前兩份都保留）
- IMP 加總分期的實際句型
- IMP 句型的特殊情況：TX N0 M0（Occult carcinoma）目前印 `TXN0M0, occult carcinoma`；Tis 印 `TisN0M0, stage 0`；IMP 的 T 用 AJCC 寫法 `TX`（模板選項印 `Tx`）
- 勾選表可填文字的欄位（已提供輸入欄位，見 `docs/decisions.md` 2026/12/22）寫法待確認：(1) `Imaging Protocol`、Location `Other` 的文字取代 `____`，後面的空白照模板保留，沒填仍印 `____`；Location 勾 Other 但沒填部位時印 `____`，是否要提醒；(2) 「6. Other findings:」下每行前面加兩格空白（接在模板那一行的兩格空白後），是否符合報告系統的寫法
- 勾選表 Size 勾「Non-measurable」或未勾時，`Measurable: ____ cm` 的大小欄怎麼印（目前印 `____`）
- Impression 是否一律由異常 Findings 編號重寫；建議句是醫師指定還是可依發現類型預設
- 自由文字報告的版面：標題與內容是否一律分兩行（C 的 `Study Type:`、D 的 `3.Vessels:` 原文寫在同一行）；D 段落編號第 2 項原文為 `2,Mediastinum`，目前統一印 `2.`；Impression 只有一條時不編號是否可以
- 關鍵字輸入格式沒有涵蓋的欄位要怎麼寫：B 的原發癌（`Clinic information`）與簡稱、D 的 `CLINICAL INFORMATION`、A 的 Comparison 中「穩定的項目」；肺以外的非肺葉段落（如 D 的 Vessels、B 的 Mediastinum 異常）用什麼名稱輸入
- 常見句型的觸發寫法：穩定 GGO 目前要寫 `GGO 4 mm, stable`、術後變化要寫 `post-op thickening + stitches, stable`，其他寫法（例如 `no change`、cm）改由 LLM 寫；多個肺葉的術後變化（report_16 的 `right upper,left upper lobe`）是否也要用句型；D 的 12 個月追蹤句只在 `rec` 只寫 12 個月追蹤時使用，其他月數是否也有固定句
- 預計最多幾位醫師會同時使用；產生草稿最多可接受等幾秒（決定 `LLM_MAX_CONCURRENT` 與 `LLM_QUEUE_TIMEOUT`，目前暫定 1 個、30 秒）
- 非同步產生草稿（`docs/tasks.md` #16）：排隊最多可等幾分鐘（暫定 5 分鐘，`DRAFT_MAX_WAIT`）、最多幾份同時排隊（暫定 20 份，`DRAFT_MAX_QUEUED`）。已知使用者約 20 多位，尖峰時同時使用的人數仍待確認
- Findings 段落順序（醫師 2026/12/22 回覆：異常與正常寫在一起，依「心 → 肺 → 縱隔 → 骨 → 其它」排列）：初版只調整段落順序、不改正常句（見 `docs/decisions.md` 2026/12/22），範例與問題整理在 `docs/doctor-review/findings-order-sample.md`。待確認：(1) 各格式的順序是否正確；(2) 心臟是否單獨成段：A、C 的心臟寫在縱隔那句裡（A `The heart and great vessels are unremarkable.`、C `The heart size is within normal limits.`），要分段需醫師提供分開的正常句原文，A 若要「骨」段也需正常句；(3) 肋膜、肺門、胸壁、血管、軟組織的歸類（初版：A 的 Pleura and Chest Wall、D 的 Pleural Spaces 歸肺，A 的 Mediastinum and Hila、C 的 Mediastinum ,Hila and Pleura、D 的 Vessels 歸縱隔）；(4) 肺有異常時其餘正常的寫法，特別是 B 的肺正常句 `The lungs are clear…` 不能與異常句並存；(5) 心、縱隔、骨的異常是否新增 `heart:`、`mediastinum:`、`bone:` 輸入寫法（目前只能寫在 `other:`）；(6) `other:` 段落的標題初版借用格式 D 的 `Others`；(7) A 的 Comparison 段位置（初版放在異常肺葉之後）。上方「規則」中「有異常的肺葉在 A、C 格式中各自成一段，放在 Findings 最前面」與初版不同，待醫師確認後由人修改

### B. 保守做法，待試用回饋

可能影響內容正確，所以系統不猜：報錯、留空、標示或提醒，由醫師處理。缺少的正常句由醫師提供，不自行補寫。

- 修訂分期兩份勾選表超過 4000 字時怎麼處理（範例約 5500 字，目前只提醒；報告系統的字數算法，換行算幾個字）；修訂版是否也要 IMP 行（目前依 F11 附上重新產生的 IMP；範例的修訂版沒有）
- 再次修訂（貼回的內容已有修訂版＋原版）怎麼處理：目前拒收，請醫師只貼要修訂的那一份
- T0＋M0（AJCC 第 9 版無總分期）：目前照樣產生勾選表並提醒，IMP 只印 `T0N1M0 (AJCC 9th edition).`、不印總分期，前面仍是模板原文 `Lung cancer, preliminary imaging staging`；這樣寫是否可以，或 T0 時是否根本不該附肺癌勾選表
- T0 搭配 M1 時：依「有 M1 時不看 T、N」照印 IVA／IVB，並提醒醫師確認勾選（2026/12/23 起加提醒）；Tis 搭配 M1 時（Tis 依定義只有 N0、M0）：不產生勾選表，請醫師修正 T 或 M 的勾選（2026/12/23 起；原本照印 IVA／IVB）。這樣處理是否可以
- 「T 分期取所有勾選條件中最高者」是否也適用於 TX、T0、Tis：目前這三項與其他 T 同時勾選時回報「T 勾選了多個類別」（例如 Tis＋T1a 不自動取 T1a）
- N、M 勾了多個類別時是否也取最高者（例如 M1a 胸膜積水＋M1b 單一胸外轉移 → M1b；N1＋N2a → N2a）：目前回報「勾選了多個類別」請醫師只留一個
- 格式 A 的 Recommendation 預設句需要月數（`{months}`），沒給月數時目前不印 Recommendation；格式 B 沒給簡稱（`{primary_cancer_short}`）時不印全部正常的 Impression 與 Recommendation
- 寬鬆輸入（`app/loose.py`，見 `docs/decisions.md` 2026/12/29）：(1) 病灶和手術寫在同一行（例如 `Rt lung nodules post Rt VATS`）時，目前提問「目前仍有，還是已手術切除？」，答已切除只寫手術史；沒回答就照原文印並提醒，這樣問是否恰當；(2) 各部位的詞表與放的段落（例如冠狀動脈放 Heart、乳房與胸壁放 Chest Wall and Bones、甲狀腺放 Others）是否正確；(3) 只寫左右側的肺部發現印在 `Right Lung:`／`Left Lung:`／`Both Lungs:` 小標題下，是否可以；(4) 有異常的段落整段不印正常句（例如寫了縱隔小淋巴結，就不印 `No mediastinal mass.`），是否可以；(5) `No A and B`（沒有寫左右側、肺葉或大小時）當成兩者都沒有，是否符合醫師的寫法
- 關鍵字一行寫不下時能否換行接續（目前沒有冒號的行會回報錯誤）；`CMP` 只有年月（如 `2023/03`）時目前回報錯誤、不補日
- LLM 寫異常句（`app/sentences.py`）：(1) prompt 範例（`app/prompts/sentence_examples.yaml`，取自 report_03、06、09 並刪去關鍵字沒有的內容；另有一個虛構範例示範 `prev` 寫成 previously、`R/O` 寫成 differential diagnosis includes，2026/12/30）是否可用；(2) 逐句比對的部位詞與發現詞表是否需要增減（例如 post-op 與 stitches 視為同一類、decrease 與 response 視為同一類）；(3) 多個肺葉寫在同一行時，段落標題目前印 `Right Middle Lobe, Right Lower Lobe`；(4) `other` 的句子目前不放標題，放在報告哪個段落待定；(5) LLM 無法使用時改放關鍵字原文，Impression 印成 `LLL: part solid nodule 16.3mm, ...`，是否可以
- 報告檢查（F6，`app/report_checks.py`）的判定方式請確認：(1) report_06（Findings 寫 `MLL`、Impression 寫 right lower lobe）與 report_16（上葉標題下寫 LLL 的病灶）不在 spec 列出的錯誤範例中，但程式判定為不一致，是否確為錯誤；(2) 檢查項 5 以 Impression 第一項當作主要病灶，與 Location 比對；(3) 檢查項 4 的判讀類別只分 malignant（meta、malignancy、carcinoma、tumor…）、indeterminate、benign（benign、inflammatory），是否要增加；(4) Findings 沒寫比較日期而 Impression 寫了（report_02、05、07）目前不提醒；(5) N2 未細分也列入檢查項 7
- 自由文字報告畫面（初版，見 `docs/decisions.md` 2026/12/22）的組合規則待確認：(1) 關鍵字沒有涵蓋的欄位（A 的 Comparison 穩定項目、B 的原發癌與簡稱、D 的 CLINICAL INFORMATION）目前在畫面另外填，A 有 CMP 時 Comparison 穩定項目必填；(2) `rec` 的放法：A 的 rec 只寫追蹤月數（例如 `f/u 3m`）時用預設建議句，其他寫法照原文放進 Recommendation 並提醒；C、D、E 沒有 Recommendation 段落，rec 原文放在 Impression 最後一條；(3) B、D 的肺部異常寫進 Lungs and Pleura／Lungs 段落，取代該段正常句（B 的正常句也寫了肋膜）；(4) B 沒有放 `other:` 的段落，目前回報錯誤請改用格式 E；(5) 勾選表附在自由文字後面（已做，勾選「附上肺癌勾選表」）：依範例空一行接在 Impression 後面，字數以合併後全文計算，超過 4000 字只提醒；合併後超過 4000 字時報告系統要怎麼處理（拆成兩份？）待確認
- 醫師輸入模擬測試（2026/12/22，45 組虛構輸入）發現的問題：(1) 格式 A、C 全部正常（只填 CMP、沒有異常）時，設定檔沒有「全部正常」的 Impression 句，目前 Impression 留空並提醒，請提供原文；(2) C、D、E 沒有 Recommendation 段落，rec 目前照關鍵字原文放成 Impression 最後一條（例如 `2. f/u 6m`、`2. no f/u needed`），請提供各格式追蹤建議的寫法（D 只有 `follow up 12m` 有句型）；(3) CMP 是否接受民國年（例如 `115/06/18`），目前回報「比較日期無法辨識」；(4) D 的追蹤句 `follow-up in 12 months …` 改依範例 report_04、20 接在 Impression 最後一條下面、不編號（原本印成 `2. follow-up …`），範例該行前面有一格空白，目前不印空白，是否要保留；(5) 格式 E 的多個 `other:` 改合成一段 `Others`、放在第一個 other 的位置（原本每行各印一個 `Others:` 標題）；(6) 報告檢查第 4 項新增「正常句與異常描述矛盾」（例如 `other: enlarged subcarinal LN` 與正常句 `No mediastinal or hilar lymphadenopathy.` 並存），比對的器官與寫法在 `app/report_checks.py`（淋巴結、肋膜積水、氣胸、心包膜積液、心臟變大、骨頭、新的或有變化）是否足夠；長期做法是否改為有異常時不印該器官的正常句（需醫師提供拆開的正常句原文）
- 自動勾選肺癌勾選表（F9，`app/prefill.py`，見 `docs/decisions.md` 2026/12/29）：看不出來的留空，由醫師勾選。請確認：(1) 沒寫淋巴結或轉移時不自動勾 N0、M0，是否可以；(2) 寫 likely、suspicious 的轉移照勾，R/O、possible 不勾，是否恰當；(3) T 只依大小勾，寫了侵犯、塌陷，或病灶是 GGO、部分實質時留空；(4) 同側不同肺葉的轉移結節勾 T4、對側肺或惡性積液勾 M1a、肝腎上腺骨腦等胸外轉移依數量勾 M1b／M1c1／M1c2；(5) 看不懂的發現由醫師逐項確認「與分期無關」後略過（2026/12/30），寫到轉移、惡性、侵犯、縱隔肺門、淋巴結的不能略過，這個範圍是否恰當

### C. 上線前必須確認

會印出可能錯誤的分期或判讀，而且系統沒有提醒。能改成 B 類做法的先改；不能改的集中成是非題，一次問完。

- 統一格式的正常句（`config/formats/U.yaml`，見 `docs/decisions.md` 2026/12/29）：部分句子由使用者提供（網路資料＋AI 整理），不是醫師原文；沒輸入的部位會自動印出，等於替醫師寫下陰性結論（例如縱隔腫塊、鎖骨上與腋下淋巴結、胸壁腫塊、氣管通暢、肝臟與腎上腺），請醫師逐句確認。沒有輸入異常時的 Impression（依檢查目的，6 種，另有「No significant change since…」）與胸部腫瘤術後追蹤的術後變化句也是暫定句。題目見 `docs/doctor-review/unified-format-sample.md` 問題 1、2

### 上線前試用（約 15 分鐘，取代逐條確認）

- 醫師用去識別化或虛構的內容產生幾份報告（至少含一份附勾選表的），貼進報告系統，確認版面、換行與字數沒有問題。
- 告訴醫師哪些是暫定寫法，以及每份報告仍須審閱後才簽發。
- 說好回報方式：哪個格式、哪裡不對、應該怎麼寫；不附病人資料。上線初期每週主動詢問一次「最常手動改哪裡」。
