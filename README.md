# 胸部 CT 報告草稿產生系統

醫師輸入關鍵字和勾選，系統產生胸部 CT 報告草稿與肺癌勾選表（AJCC 第 9 版分期），醫師審閱後貼回報告系統。

- 開發說明：`CLAUDE.md`
- 需求規格：`docs/spec.md`
- 實作順序：`docs/tasks.md`

## 資料說明

`data/samples/free_text/` 的 20 份報告已移除檢查單號與醫師簽名；`data/samples/lung_form/` 的兩份勾選表範例不含病人識別資料。新增樣本前請先去識別化。

## 執行

```
pip install -r requirements.txt
pytest
uvicorn app.main:app --reload
```

## 協作流程

1. 從 Issues 挑一項（對應 `docs/tasks.md`），指派給自己再開始做。
2. 從最新的 `main` 開分支：`git switch main && git pull && git switch -c feat/<名稱>`。
3. 先寫測試再寫程式，本機 `pytest -m "not llm"` 全部通過；開 PR 前一定要先做 code review（`/code-review`），修正後再 push。
4. 開 Pull Request，在描述寫 `Closes #<Issue 編號>`，依範本勾選檢查清單。
5. CI 通過即可自行合併到 `main`（不需核准）；`main` 不能直接 push。
6. 動到 `config/`、`data/templates/`、`docs/spec.md` 會自動通知負責人審核（見 `.github/CODEOWNERS`），不會擋住合併，但建議等負責人看過再合併。
