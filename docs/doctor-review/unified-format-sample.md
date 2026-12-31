# 統一報告格式（請醫師確認）

原本每次要先選 A–E 其中一種格式，現在改成**一種格式**，不用再選。一行寫一個發現就好；沒寫有沒有打顯影劑時，系統會問您。

**目前是暫定版。** 部分句子是由網路資料與 AI 整理的，不是您的原文，所以上線前請您逐句看過。

- 段落順序依您先前的回覆：心 → 肺 → 縱隔 → 骨 → 其它。
- 下面三個範例由系統實際產生，病灶內容是虛構的。
- **只印您寫到的部位**，沒有寫的不會出現。正常的部位想寫進報告，請自己寫一行，例如 `No pleural effusion`。

---

## 範例一：無顯影劑，沒有輸入任何異常

```
Clinical Information:


Technique:
Axial imaging of the chest was obtained without contrast.
Evaluation of the hila, vessels and upper abdominal organs is limited without IV contrast.

Findings:

Impression:
```

- **Clinical Information** 留空由您填寫，也可以在畫面上先輸入。
- **Impression**：系統會問這次為什麼做檢查，再寫對應的句子；略過就留空並提醒，見問題 2。

## 範例二：有顯影劑

其他段落都和範例一相同，只有 Technique 不同，也不印「沒打顯影劑所以評估受限」那一句：

```
Technique:
CT of the chest with IV contrast.
```

有打顯影劑時，也不會自動寫沒有肺栓塞（pulmonary embolism），因為要看顯影時相。需要時請您自己寫。

## 範例三：有顯影劑，多項異常

```
Clinical Information:


Technique:
CT of the chest with IV contrast.

Comparison:
CT chest dated 2023/12/18

Findings:

Lungs:
Left Upper Lobe:
A ground-glass opacity (GGO) measuring 4 mm is noted in the LUL. There has been no change in the size or appearance of this GGO compared to the previous CT scan performed in 2023/12/18. This stability suggests a benign etiology, though continued monitoring is advised.
Right Upper Lobe:
There is focal interlobular thickening over the right upper lobe. Adjacent to this area, surgical stitches are visualized, consistent with previous operative intervention.

Impression:
1. Stable GGO measuring 4 mm in the LUL with no change since the previous CT scan in 2023/12/18.
2. Focal interlobular thickening with adjacent surgical stitches in the right upper lobe, consistent with post-operative changes. This appears stable when compared to the prior study from 2023/12/18.

Recommendation:
Continue clinical follow-up. Another imaging study may be warranted in 3 months.
```

- 肺有異常時依肺葉列出，也不會自動說「其餘正常」。
- 有輸入比較日期才印 Comparison；Others 和 Recommendation 有輸入才印。

---

## 請醫師確認

1. **下面這些句子可以用嗎？** 要改的話，直接寫上您要的句子。標 ★ 的不是您的原文。

   | 段落 | 句子 |
   | --- | --- |
   | Technique（無顯影劑）第一句 | `Axial imaging of the chest was obtained without contrast.` |
   | Technique（無顯影劑）第二句 ★ | `Evaluation of the hila, vessels and upper abdominal organs is limited without IV contrast.` |
   | Technique（有顯影劑）★ | `CT of the chest with IV contrast.` |

2. **沒有任何異常時，Impression 這樣寫可以嗎？** 由您在畫面上選檢查目的，系統印對應的句子。全部都不是您的原文 ★。

   | 檢查目的 | Impression |
   | --- | --- |
   | 一般檢查，無癌症病史 | `No acute abnormality in the chest.` |
   | 因症狀檢查 | `No CT findings in the chest to explain the patient's （症狀）.` |
   | 懷疑癌症或找原發病灶 | `No CT evidence of malignancy in the chest.` |
   | 癌症追蹤（沒有開過胸部手術） | `No CT evidence of recurrent or metastatic disease in the chest.` |
   | 胸部腫瘤術後追蹤 | 同上一列 |
   | 已知癌症，初次分期 | `No CT evidence of nodal or distant metastasis in the chest.`（原發腫瘤由您另外寫） |

   有填舊片日期時，下一行會再印 `No significant change since （日期）.`，並提醒您確認。

3. **癌症追蹤的專用句要怎麼處理？** 我們建議由您勾選才印，目前不會印：
   - `No evidence of pulmonary metastases in a patient with a history of … status post-surgical resection.`
   - `There are no lytic or sclerotic lesions suggestive of osseous metastases.`
4. **肺有異常時，要不要自動加上這句？** 目前不會加。兩肺有瀰漫性病變時，這句可能不適用。
   - `No additional nodules, masses, or significant parenchymal changes are noted in the remaining lung fields.`
5. **標題與編號：** 目前用 `Findings:`、不加編號。您要改成 `FINDINGS:`，或加上 `1.`、`2.` 嗎？
