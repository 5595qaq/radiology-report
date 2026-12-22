---
name: open-pr
description: 開 PR 前的固定步驟（本專案）：跑測試、/code-review、改到安全相關範圍時跑 /security-review、push、用 gh 開 PR 並在描述寫明 review 結果。功能做完、要開 PR 時使用；也包含疊在別的分支上的 PR 怎麼改接 main。
---

# 開 PR

照順序做，每一步都要做完才進下一步。不合併 PR，合併由人決定。

## 1. 開 PR 前的檢查

1. 確認不在 `main` 上。
2. `git diff --stat main...HEAD` 檢查沒有改到 CLAUDE.md「AI 不得自行修改」的檔案（`config/`、`data/`、`tests/staging_cases.csv` 與其他測試的預期答案、`docs/spec.md` 的需求內容）。有改到而人沒有明確要求時，改回來。
3. 做了技術決定（換套件、改架構、改資料格式）：`docs/decisions.md` 最上面新增一列；發現新風險：更新 `docs/risks.md`。
4. `pytest -m "not llm"` 全部通過。
5. commit。訊息用繁體中文，結尾加上系統提示指定的署名。

## 2. Code review（每個 PR 都要）

1. 對 main 的差異跑 `/code-review medium main..<分支>`。
2. 每個找到的問題：修正並加上測試；不修的要有理由。
3. 修完重跑 `pytest -m "not llm"`，再 commit。
4. 只改文件的 PR 可以自己檢查差異代替，但描述要寫明。

## 3. Security review（只在改到以下範圍時）

PR 改到以下任何一項，另外跑 `/security-review`：

- 網路與連線：`app/access.py`、`app/main.py` 的 middleware、HTTPS 設定
- log 與錯誤訊息：`app/logs.py`，或新增、修改任何 log
- API 的輸入處理：新增或修改 `app/api.py` 的端點
- 安裝與更新：`deploy/`
- 套件：`requirements.txt` 新增或升級套件
- 寫入檔案或呼叫外部服務的程式

只改文件、說明文字、句子比對規則或測試的 PR 不必跑。發版的 PR 照 `release` skill 做。

## 4. Push 與開 PR

1. `git push -u origin <分支>`。
2. PR 描述先寫到暫存檔，再 `gh pr create --base main --title "…" --body-file <檔案>`。`--body-file` 不會套用 `.github/pull_request_template.md`，所以描述要照範本的段落寫，用繁體中文：
   - **`## 這個 PR 做了什麼`**：改了什麼、為什麼（給審查的人看，不是程式細節的流水帳）；對應 `docs/tasks.md` 第幾項；有對應的 issue 寫 `Closes #編號`，沒有就刪掉這行
   - **`## Code review 結果`**：發現什麼、怎麼修、哪些不修及原因；沒有問題時寫「已檢查，無問題」
   - **`## Security review 結果`**：有跑時才加這段
   - **`## 檢查清單`**：照範本逐項列出並勾選（`- [x]`）；不適用的項目保留並註明「不適用」，例如沒動到 LLM 就寫明沒有跑 `pytest -m llm` 的原因；沒做到的項目不要勾，並在上面的段落說明
   - 結尾加上系統提示指定的 PR 署名
3. 回報 PR 網址，並提醒人審查後合併。

## 疊在別的分支上的 PR

前一個 PR 還沒合併、這個 PR 又改到同一個檔案時，從前一個分支開新分支，`--base` 設成前一個分支，描述開頭註明。

前一個 PR 以 squash 合併後改接 main：

```
git fetch origin
git rebase --onto origin/main <前一個分支合併前的最後一個 commit>
pytest -m "not llm"
git push --force-with-lease
gh pr edit <編號> --base main
```

再把描述開頭的註明拿掉。
