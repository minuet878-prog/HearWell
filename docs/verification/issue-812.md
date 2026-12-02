# #812 動態感、回饋感與光暈 驗收紀錄

[規格 #812](https://github.com/minuet878-prog/HearWell/issues/812)，子票 #813–#822，決策見 [ADR 0092](../adr/0092-scroll-linked-glow-and-press-shrink.md)、[拷問決定](../planning/redesign/motion-glow-grill-decisions.md)。驗證的程式版本為 `feat/812-motion`。

本人看過的設計圖（2026-12-01）：
- [動態與光暈比較頁](../planning/redesign/mockup-motion-glow.html)：選了 G1、G5、F1、F4b、F5、F6、F7、F8、D1、D3、D5。D2 後來拿掉。
- [不建議效果示範](../planning/redesign/mockup-motion-not-recommended.html)：X1–X8 都不選。
- [卡片按下比較頁](../planning/redesign/mockup-press-card-icon.html)：選 A。

實作中本人另外做的決定都寫在規格 #812 的「實作中本人補充」。

不需要交叉審查：這次只改畫面動態，沒有碰計分、門檻、資料或權限。自審（`/mattpocock-skills:code-review`）沒有「要修」的程式錯誤。審出兩處文件跟決定不一致，已補進 ADR 0092 和 `CODING_STANDARDS.md` 第 22 條。本人選要修的建議（補測試缺口、小整理）也已做完。

## 測試結果（2026-12-02）

- 前端測試：880 個全過，CSS 體積檢查包含在內。
- 前端建置：成功。
- CSS 體積：合併最新 main 後，這次在 main 之上多 536 bytes（brotli 壓縮後，28,545 → 29,081）。main 已為電腦寬版卡片把上限調到 29,000，這次再收緊到剛好 29,081。
- Django 測試：3396 個通過，跳過 1 個（合併最新 main 後）。
- 整套 e2e（`--parallel 4`）：570 個全過（合併最新 main 後）。
- Ruff 的 check 和 format 都通過。

## 驗收對照

e2e 測試都在 `e2e/main_flow.py`，表內只寫「類別.測試」；單元測試寫檔名。

| # | 證據 | 結果 |
|---|---|---|
| 1–2 | `GlowFadeTest.test_scrolling_down_shrinks_and_fades_the_glow`、`test_reduced_motion_keeps_the_glow_as_it_was` | 通過 |
| 3–5 | `ReadingProgressTest.test_a_long_page_has_a_line_as_long_as_the_scroll`、`test_a_short_page_has_none_until_its_text_doubles`、`test_a_shorter_window_brings_it_in`；`reading-progress.test.js` | 通過 |
| 6–7 | `ReadingProgressTest.test_on_a_phone_it_sits_at_the_top_and_lets_taps_through`、`test_on_a_wide_screen_it_sits_under_the_tab_bar` | 通過；iPhone 狀態列待實機 |
| 8 | `ReadingProgressTest.test_reduced_motion_keeps_the_line` | 通過 |
| 9 | `GlowFadeTest.test_a_browser_without_scroll_timelines_keeps_the_glow_as_it_was`；`reading-progress.test.js` | 通過 |
| 10 | `ReadingProgressTest.test_not_printed` | 通過 |
| 11–12 | `PressShrinkTest.test_pressed_cards_shrink_and_their_icon_grows`、`test_other_blocks_that_are_one_link_shrink`、`test_pressed_buttons_shrink` | 通過 |
| 13–14 | `PressShrinkTest.test_a_disabled_button_does_not_shrink`、`test_tabs_switches_choices_and_text_links_do_not_shrink` | 通過 |
| 15 | `PressShrinkTest.test_keyboard_focus_does_not_shrink` | 通過。照本人 12-02 補充：只有空白鍵按住按鈕時會縮 |
| 16 | `PressShrinkTest.test_reduced_motion_presses_only_change_colour` | 通過 |
| 17–21 | `ChoiceFillTest` 四個測試；`choice-fill.test.js` | 通過 |
| 22–26 | `DoneTickTest` 四個測試 | 通過 |
| 27–31 | `ErrorShakeTest` 四個測試；`field-shake.test.js` | 通過 |
| 32–35 | `save-buzz.test.js`；`AnswerApp.test.jsx` 的送出震動 | 通過；Android 手感待實機 |
| 36–38 | `FirstScreenStaggerTest` 三個測試；`in-view.test.js` | 通過 |
| 39–45 | `SlideUpInViewTest` 七個測試；`FirstScreenStaggerTest.test_reduced_motion_shows_the_first_screen_at_once` | 通過 |
| 46–51 | `TabFadeTest` 七個測試；`switch-slide.test.js` | 通過 |
| 52 | 人工對照 ADR 0006、0029、0077、0092（自審與規格審查） | 通過 |
| 53 | 上面的測試結果；`PressShrinkTest`、`SlidingPillTest` 已依規格改寫 | 本機通過；CI 待 PR |

## 待本人實機看

1. **光暈**：往下捲時縮小、變淡，捲到底以很淡的樣子留在頂端。
2. **閱讀進度線**：手機上在 iPhone 狀態列下面，沒被「‹」和頭像蓋住。
3. **按下縮小**：卡片、按鈕、照顧旅程磚、入口卡按下的手感。滑鼠按照顧旅程磚和章節磚時，會先停在滑過時浮起的位置再縮小，看是否自然。
4. **作答選項**：底色從左填滿、勾畫出來（一般作答頁、IOI-HA）。
5. **畫勾**：「已複製」「已送出」0.25 秒變綠並畫勾；結果頁「做完了」綠條畫勾。
6. **錯欄位抖動**：例如登入頁輸入錯的密碼；捲下去和點錯誤摘要的連結各看一次。
7. **震動**：Android 按送出、儲存、複製時震一下；iPhone 照常運作。
8. **第一屏依序出現**：首頁、家人專區第一次進來時卡片依序出現，舊 Android 手機上有沒有閃一下；換分頁回來時直接在那裡。
9. **捲到才淡入上滑**：慢手機上捲到卡片時的 24px 上滑。
10. **換分頁淡入淡出**：中間內容先淡出再淡入，頁首與分頁列不動，藍色膠囊照常滑。

本人驗收結果：（待填）
