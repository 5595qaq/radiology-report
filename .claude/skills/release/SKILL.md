---
name: release
description: 準備發新版（本專案）：改 VERSION、寫給醫師與院內聯絡人的 CHANGELOG、對上一版到 main 的差異跑 /security-review、開發版 PR；人打 tag 後確認更新包。用法：/release 0.4.0
disable-model-invocation: true
---

# 發版

參數是新版本號（例如 `0.4.0`）。版本號規則：只修錯字或小錯 → 修正 +1；新功能 → 次版 +1。沒給版本號時，依變更內容建議一個，問人確認。

## 1. 準備

1. `git checkout main && git pull`，工作目錄要乾淨。
2. 找出上一版的 tag（`git describe --tags --abbrev=0`），列出之後合併的 PR：`git log <上一版>..main --oneline`。
3. 開分支 `release/<版本>`。

## 2. Security review（發版一定要做）

對上一版 tag 到 main 的全部差異跑 `/security-review`，明確告訴它要看 `git diff <上一版> main`，不是目前分支。找到的問題先另開 PR 修好、合併後再發版。

## 3. VERSION 與 CHANGELOG

1. `VERSION` 改成新版本號。
2. `CHANGELOG.md` 最上面（說明文字之後、上一版之前）新增 `## <版本>`：
   - 給醫師與院內聯絡人看，寫「醫師會看到什麼不同」，不寫程式細節。
   - 依對象分小節，例如「關鍵字寫法」「AI 寫的句子」「院內聯絡人」。
   - 開發用的改動（測試工具、bench、CI）不寫。
   - 有仍在等醫師確認、會影響試用的事項時，加一節「仍在等醫師確認」。
3. 確認更新程式取得的是這一段：
   ```
   python -c "from deploy.update import changelog_section; print(changelog_section(open('CHANGELOG.md', encoding='utf-8').read(), '<版本>'))"
   ```
4. `pytest -m "not llm"`（`tests/test_health.py` 會檢查 VERSION 與 CHANGELOG）。

## 4. 開 PR

照 `open-pr` skill 做（含 code review），描述另外寫：

- 涵蓋哪些 PR、哪些不寫進更新說明及原因
- Security review 的結果（第 2 步）
- 合併後由人執行的發版步驟：
  ```
  git checkout main && git pull
  git tag v<版本> && git push origin v<版本>
  ```

**不要自己打 tag 或 push tag**：發版對外，由人執行。

## 5. 人推了 tag 之後

1. `gh run list --workflow release.yml --limit 1`，用 `gh run watch <編號> --exit-status` 等它完成。
2. `gh release view v<版本> --json assets` 確認有 `radiology-report-<版本>-darwin-arm64.zip`。
3. 下載到暫存資料夾（不要放進專案），確認 `manifest.json` 與 `src/VERSION` 是新版本號、`src/CHANGELOG.md` 在裡面。
4. 回報 Release 網址，並提醒照 `docs/deploy.md` 在 Mac mini 更新。
