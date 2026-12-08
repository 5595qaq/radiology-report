## 這個 PR 做了什麼

<!-- 簡述變更；對應 docs/tasks.md 第幾項 -->

Closes #

## Code review 結果

<!-- 開 PR 前必做。列出發現的問題、怎麼修；不修的寫原因。沒有發現問題也要寫「已檢查，無問題」 -->

## 檢查清單

- [ ] 開 PR 前已做 code review（`/code-review`），問題已修正或說明不修原因
- [ ] 先寫測試再寫程式，本機 `pytest -m "not llm"` 全部通過
- [ ] 有動到 LLM 的部分：已在 Mac mini 跑過 `pytest -m llm`（沒動到可略過）
- [ ] 沒有改動 `config/` 內的醫師原文（若有，已說明原因並請醫師確認）
- [ ] 分期、勾選表、正常句、一致性檢查是用規則實作，沒有交給 LLM
- [ ] 輸出維持 CRLF、勾選表縮排與 `data/templates/lung_form.txt` 一致
- [ ] 沒有連外網，沒有把報告內容寫入 log 或檔案
- [ ] 新增的範例資料已完全去識別化
