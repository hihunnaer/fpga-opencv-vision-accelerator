# STATUS — census-sgm-stereo（v2.0：硬體校正前端，2026-12-22）

**結論：v2.0 規格的 gate 全部達標。原始（有畸變、沒對齊）影像對 → 硬體校正 → census → SGM → 視差，整條管線與 golden 逐位元相同。**
主設計（II=1）20 MHz gate 三個 seed 都過。另有一項額外目標未完全達成。v2.0 搭配 II=2 引擎，50 MHz 只有 2/3 seed 達到（見「未達成與限制」）。
本頁數字來自封存的 v2.0 驗證，重新整理公開版文件和打包流程後，沒有重跑完整的 P&R。

RTL sha256 `3cfb45d9…`，所有模擬、mutation、coverage、品質與 P&R 報告都由這個 hash 產生（gate `reports_match_current_rtl`）。

## v2.0 gate 逐條實測

| # | Gate | 實測 | 結果 |
|---|---|---|---|
| 1 | Golden remap == `cv2.remap`（INTER_LINEAR、邊界補 0、CV_16SC2），≥20 張 | OpenCV 固定 5.1.0；26 張、3 種 map（完整、壓縮、隨機），11.2 M 像素，**0 mismatch** | PASS |
| 2 | Map 壓縮誤差，目標 max ≤ 1/8 px | 16x16：max **1/32 px**、平均 0.18/32 px；32x32：max 3/32 px。15.6 Mbit → 51 kbit | PASS |
| 3 | RTL 校正 == `cv2.remap`，≥20 張、隨機 back-pressure、多 seed | 隨機 58 張 + 變體 65 張 + 完整 Motorcycle，**0 mismatch** | PASS |
| 4 | 原始影像 → 視差整條管線 == golden | D=16（II=1、II=2）69 張 + D=64 完整影格 2 張，**0 mismatch** | PASS |
| 5 | Line buffer：行數與 EBR 由推導得出 | N ≥ U + Dn + 1 = 28，取 32；EBR 2 x (16 + 4) = 40，合成 71 + 40 = **111**，與推導一致；shadow model 48,629,388 次讀取 0 violation | PASS |
| 6 | 品質三欄（bad-2，Motorcycle，D=64） | 不校正 93.88 %；**RTL 校正 12.05 %**；原始已校正 10.30 %。較公平的基準：不校正但先做最佳單一平移 = 64.32 % | PASS |
| 7 | ECP5 P&R，不加 `--timing-allow-fail`，20 MHz 3 seed | **24.29 / 24.32 / 25.03 MHz**，3/3 過；21,208 LUT4、10,784 FF、111 DP16KD、14 MULT18X18D；comb 55 %；63.4 fps @741x500 | PASS |
| 8 | v1.x 的 33 個 gate 仍全過 | `reports/summary.json` 共 **53 個 gate（v1.x 33 + v2.0 20）全過** | PASS |
| 9 | 乾淨室 `make all` | 原始 v2.0 版本在全新目錄完成，結束碼 0，53/53 項通過 | PASS |

校正相關模擬合計 **1,209 張、5,698,695 像素、0 mismatch**：random 58、variants 65、miss 16、errors 27、regs 1、limits 7、fuzz 960、full 69、Motorcycle 6。
Mutation：校正 20/20、v1.x 38/38。Coverage：校正 line 98.15 % / branch 97.33 %，v1.x 98.59 % / 89.87 %。Formal 全部如預期。

資源（ECP5-85F）：校正前端單獨 2,127 LUT4、2,281 FF、40 DP16KD、14 MULT，78.24 MHz（1 seed）。Critical path 仍在 SGM 水平 recurrence。
影格週期 383,358 拍（370,500 像素，額外 3.5 %）。

## v2.0 修正
- **嚴重**：影格需要超過 2,048 個 map 格點時（例如 1024x768）位址繞回，286,704 個錯誤像素而 STATUS = 0。現在有 STATUS[6]，並寫明上限。
- ENABLE = 0 時仍會吃掉輸入；最後一行沒有 TLAST 時 FRAMES 停住。兩者都修正並加測試，且確認新測試在舊 RTL 上會失敗。
- 不校正的基準原本寫 89.13 %，不公平；改用最佳平移 64.32 %。
- 新 gate 原本會接受舊 RTL 的報告；現在所有報告都帶 RTL hash。細節見 docs/bug_log.md #30–41。

## 未達成與限制
- **v2.0 + II=2 引擎沒有穩定達到 50 MHz**：54.73 / **49.64** / 53.30 MHz。原本當 gate 跑，seed 2 沒過。沿用相同門檻與 seed，這項額外目標列為 2/3。規格要求的 II=1 不受影響。
- **原始影像對是合成的**（Motorcycle 反向套上已知相機模型）。沒有接過真實相機；相機標定不在範圍內。
- RTL 校正比原始已校正差 1.75 點：0.8 點是原始相機沒拍到的邊界，其餘是合成測試的二次重取樣。
- 預設每台相機 2,048 個格點：1024x480 可以，1024x768 要用 NA=12 或 G=5 建置（這兩種大影格設定沒有做 P&R）。
- 改暫存器或 map 前必須等管線內沒有影格（SGM 在自己的 SOF 才取樣設定）。
- `scripts/vivado/impl_xc7z020.tcl`（含 stereo_top 選項）**尚未執行**。

## 封存驗證的範圍

原始 v2.0 在全新目錄重建時，各組 P&R 的 Fmax 與兩個壓縮 bitstream 的大小均一致（1,034,994 和 1,187,481 bytes）。[總結](reports/summary.json)、[時序與資源報告](reports/ppa.md)及各 seed 數值保留在此。未包含 bitstream、相機原圖或其衍生影像。執行 `make verify-reports` 可核對封存報告及原始碼指紋。重新跑全部測試的方式見[繁體中文說明](README.zh-TW.md)。
