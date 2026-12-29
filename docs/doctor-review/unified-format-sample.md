# 統一報告格式：初稿（請醫師確認）

目前系統有 A–E 五種格式，每次都要先選。看過您提供的 20 份報告後，我們發現骨架其實相同，想改成**一種格式**，以後不用再選。

程式還沒有改，等您確認後才動手。**請先看下面三個範例，再回答文末的 6 個問題。**

- 固定的正常句都取自您的報告，沒有改寫。各格式寫法不同時，先選了其中一句，您可以換。
- 段落順序依您先前的回覆：心 → 肺 → 縱隔 → 骨 → 其它。
- 範例是手工排的示意，病灶內容是虛構的。

---

## 範例一：全部正常

```
Clinical Information:


Technique:
Axial imaging of the chest was obtained without contrast.

Findings:

Heart:
The heart is normal in size. No pericardial effusion.

Lungs:
The lungs are clear with no evidence of nodules, masses, or consolidation in either lung.

Pleura:
No pleural effusion or thickening.

Mediastinum:
No evidence of pathological enlargement or lymphadenopathy.

Vessels:
unremarkable.

Bones & Soft Tissue:
No significant osseous lesions or soft tissue masses.

Impression:
（待您提供，見問題 3）
```

- **Clinical Information 一律留空**，由您填寫，系統不再帶入預設句子。

## 範例二：GGO 追蹤

```
Clinical Information:


Technique:
Axial imaging of the chest was obtained without contrast.

Comparison: CT chest dated 2023/12/18

Findings:

Heart:
The heart is normal in size. No pericardial effusion.

Lungs:
Left Upper Lobe:
A ground-glass opacity (GGO) measuring 4 mm is noted in the LUL. There has been no change in the size or appearance of this GGO compared to the previous CT scan performed in 2023/12/18. This stability suggests a benign etiology, though continued monitoring is advised.
No additional nodules, masses, or significant parenchymal changes are noted in the remaining lung fields.

Pleura:
No pleural effusion or thickening.

Mediastinum:
No evidence of pathological enlargement or lymphadenopathy.

Vessels:
unremarkable.

Bones & Soft Tissue:
No significant osseous lesions or soft tissue masses.

Impression:
Stable GGO measuring 4 mm in the LUL with no change since the previous CT scan in 2023/12/18.
```

- 肺有異常時，依肺葉列出，最後改用「No additional nodules…」描述其餘的肺，不印「The lungs are clear…」。
- 有輸入比較日期才印 Comparison。

## 範例三：術後追蹤，有多項異常

```
Clinical Information:


Technique:
Axial imaging of the chest was obtained without contrast.

Comparison: CT chest dated 2023/12/18

Findings:

Heart:
The heart is normal in size. No pericardial effusion.

Lungs:
Right Upper Lobe:
There is focal interlobular thickening over the right upper lobe. Adjacent to this area, surgical stitches are visualized, consistent with previous operative intervention.
Right Middle Lobe:
a dense nodule in RML size 3.5mm
No additional nodules, masses, or significant parenchymal changes are noted in the remaining lung fields.

Pleura:
No pleural effusion or thickening.

Mediastinum:
No evidence of pathological enlargement or lymphadenopathy.

Vessels:
Atherosclerotic plaques present in the coronary arteries.

Bones & Soft Tissue:
No significant osseous lesions or soft tissue masses.

Others:
internal fixation plate over left clavicle.

Impression:
1. Focal interlobular thickening with adjacent surgical stitches in the right upper lobe, consistent with post-operative changes. This appears stable when compared to the prior study from 2023/12/18
2. a dense nodule in RML size 3.5mm
3. Atherosclerotic plaques present in the coronary arteries.

Recommendation:
Continue clinical follow-up. Another imaging study may be warranted in 3 months.
```

- Others 和 Recommendation 有輸入才印。

---

## 請醫師確認

1. **可以把 A–E 統一成這一種格式嗎？** 如果某類報告一定要保留原本的寫法，請告訴我們是哪一類。
2. **各段的正常句可以嗎？** 要換哪一句，直接寫上您要的句子即可。請特別看 Pleura：這句沒有提到氣胸（pneumothorax），您在部分報告裡有寫。
3. **全部正常時，Impression 要寫什麼？** 您的報告裡只有癌症追蹤的句子，沒有通用的寫法。
4. **癌症追蹤的專用句要怎麼處理？** 我們建議由您勾選才印，不自動帶入：
   - `No evidence of pulmonary metastases in a patient with a history of … status post-surgical resection.`
   - `There are no lytic or sclerotic lesions suggestive of osseous metastases.`
5. **肺有異常時，要不要自動加上「No additional nodules, masses, or significant parenchymal changes…」？** 兩肺有瀰漫性病變時，這句可能不適用。
6. **標題與編號：** 範例用 `Findings:`、不加編號。您要改成 `FINDINGS:`，或加上 `1.`、`2.` 嗎？
