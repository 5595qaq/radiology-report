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
