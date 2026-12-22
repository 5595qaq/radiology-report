# Findings 段落順序：初版範例（請醫師確認）

依您的回覆，Findings 改為**心 → 肺 → 縱隔 → 骨 → 其它**，異常與正常寫在同一類裡（不再把異常肺葉單獨放最前面）。

這一版**沒有改動任何一句正常句**，只調整段落順序。有幾段原文同一句講到兩個部位（例如心臟寫在縱隔那句裡），暫時整句放在其中一類，請您看過後回答文末的問題。

以下範例由系統實際產生。異常句用的是設定檔裡您提供的常見句型，病灶內容是虛構的。

---

## 格式 A：肺癌追蹤（含術後）

```
Findings:

Right Upper Lobe:
There is focal interlobular thickening over the right upper lobe. Adjacent to this area, surgical stitches are visualized, consistent with previous operative intervention.

Comparison:
Comparing with the previous study from 2023/12/18, the post-operative changes appear stable. No new abnormalities or significant interval changes are observed.

Other Lung Fields:
No additional nodules, masses, or significant parenchymal changes are noted in the remaining lung fields.

Pleura and Chest Wall:
No pleural effusions or pneumothoraces. The chest wall appears intact without masses or deformities.

Mediastinum and Hila:
No mediastinal or hilar lymphadenopathy. The heart and great vessels are unremarkable.

Others:
Internal fixation plate in the left clavicle.
```

- 格式 A 沒有單獨的「心」與「骨」段落。心臟寫在 Mediastinum and Hila 那句裡，所以暫放在縱隔。
- Pleura and Chest Wall 暫歸「肺」（格式 B 也是 Lungs and Pleura 寫在一起），所以移到縱隔前面。
- `other:` 輸入的內容放在最後，標題暫用格式 D 的「Others」。

## 格式 B：非肺癌的癌症追蹤

```
Findings:

Heart:
The heart size is within normal limits for age. No pericardial effusion or abnormal cardiac silhouette is noted.

Lungs and Pleura:
The lungs are clear with no evidence of nodules, masses, or consolidation in either lung. There are no signs of pleural effusion.

Mediastinum:
No evidence of pathological enlargement or lymphadenopathy.

Bone Structures:
The visualized portions of the thoracic spine and rib cage are intact. There are no lytic or sclerotic lesions suggestive of osseous metastases.
```

- 原本順序是 肺 → 縱隔 → 心 → 骨，現在心移到最前面。

## 格式 C：GGO 追蹤

```
Findings:

Left Upper Lobe:
A ground-glass opacity (GGO) measuring 4 mm is noted in the LUL. There has been no change in the size or appearance of this GGO compared to the previous CT scan performed in 2023/12/18. This stability suggests a benign etiology, though continued monitoring is advised.

Mediastinum ,Hila and Pleura:
No significant lymphadenopathy is observed in the mediastinum or hila. The heart size is within normal limits. No pleural effusion or pneumothorax is observed.

Bones and Soft Tissues:
No acute osseous abnormalities or significant soft tissue findings.

Others:
Internal fixation plate in the left clavicle.
```

- 心臟與肋膜寫在 Mediastinum ,Hila and Pleura 那句裡，暫放在縱隔。

## 格式 D：結節（非 GGO）追蹤

```
FINDINGS:

1.Heart & Great Vessels:
The heart is normal in size. No pericardial effusion.

2.Lungs:
a dense nodule in RML size 3.5mm

3.Pleural Spaces:
No pleural effusion or thickening.

4.Mediastinum:
Lymph Nodes:no mediastinum enlarged L.Ns.

5.Vessels:
unremarkable.

6.Bones & Soft Tissue:
No significant osseous lesions or soft tissue masses.
```

- Pleural Spaces 暫歸「肺」；Vessels 原本接在 Mediastinum 後面，暫歸「縱隔」。
- Others 沒有輸入時不印（與原本相同）。

格式 E（自由格式）沒有固定段落，維持依輸入順序，不受影響。

---

## 請醫師確認

1. 以上順序是否就是您要的？哪一格式要調整？
2. **心臟要不要單獨成一段？** 若要，格式 A、C 需要您提供「心」與「縱隔」分開的正常句原文（現在兩者寫在同一句，系統不會自行拆句）。格式 A 若要加「骨」段，也請提供正常句。
3. 肋膜（Pleura）、肺門（Hila）、胸壁（Chest Wall）、血管（Vessels）、軟組織各歸哪一類？
4. 肺有異常時，「其餘正常」要怎麼寫？格式 A 會接 Other Lung Fields 那句；格式 B 的肺正常句是「The lungs are clear…」，不能和異常句並存。B 肺有異常時，要用哪一句描述其餘正常的部分？
5. 心、縱隔、骨有異常時，要不要新增 `heart:`、`mediastinum:`、`bone:` 這類輸入寫法？目前只能寫在 `other:`，會放在最後的 Others。
6. `other:` 內容的標題用「Others」可以嗎？
7. 格式 A 的 Comparison 段目前放在異常肺葉之後，位置可以嗎？
