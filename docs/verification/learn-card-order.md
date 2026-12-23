# 了解頁：輪播跟下面清單同順序

本人 2026-12-23 提出：輪播第一張應該是「了解助聽器選配與補助」，再來「家人專區」，照下面的卡片順序。這推翻規格 #741 P23（第一張依照顧旅程的步驟換，沒登入放「聽損模擬」）。

小改動，不碰計分、門檻、資料、權限，不需交叉審查。

| 驗收條件 | 結果 | 證據 |
|---|---|---|
| 沒登入：輪播五張跟清單同順序 | ✅ | `test_learn_stack.py` `test_the_cards_in_the_list_s_order`；e2e `LearnStackT754Test` |
| 登入且有紀錄（第 5 步）：順序一樣 | ✅ | `test_learn_stack.py` `test_logged_in_with_a_record_the_same_order` |
| 其他畫面沒變 | ✅ | `scripts/visual_diff.py`：只有未登入的了解頁（390、1024px）不同，導覽列和頁尾沒變 |

- 後端測試 3460 個全過（1 個略過）；e2e 在本機只跑 `LearnStackT754Test`（3 個全過），整套由 CI 跑。
- 本人 2026-12-23 在 8001 預覽驗收通過。
