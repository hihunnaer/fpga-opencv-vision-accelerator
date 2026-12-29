# camera-isp-3a 逐模組導讀

這份文件帶你一個模組一個模組讀完整個專案：RTL、位元精確數位孿生、韌體、測試平台與形式驗證。每一節都有相同的段落：

- **用途**：這個模組做什麼。
- **介面**：重要的埠與參數。
- **管線與延遲**：有幾級、延遲幾個 `ce` 週期。
- **關鍵程式**：以 `檔案:行號` 標示，行號已用 grep 核對過。
- **邊界情況**：容易出錯的 corner case。
- **怎麼驗證**：哪個 gate 或測試，數字多少。

所有數字都抄自 `reports/`，並註明出處。形式驗證的跑測在撰寫本文時尚未完成，結果請見 `reports/gates/formal.json`。

---

## 0. 建議閱讀順序

1. `docs/spec.md`：規格與各級契約，先建立「每一級的整數公式」。
2. `golden/isp_ref.py`：數位孿生。它比 RTL 短得多，先懂演算法。
3. `rtl/isp_top.sv`：看整條管線怎麼接、`ce` 和 `pipe_empty` 怎麼產生。
4. `rtl/skid_buffer.sv` → `rtl/frame_guard.sv` → `rtl/shadow_regs.sv`：流量控制與 frame 邊界。
5. `rtl/win5.sv`：視窗產生器與 reflect-101，最難的一個模組。
6. 資料路徑依序讀：`blc` → `dpc` → `awb_stats` → `wb` → `demosaic` → `ccm` → `gamma` → `csc`。
7. `rtl/axil_regs.sv` 與 `regmap.py`：暫存器與韌體介面。
8. `golden/awb_fw.py` 與 `tb/cocotb/test_awb_loop.py`：韌體閉迴路。
9. `tb/verilator/harness.cpp` 與 `tb/verilator/run_bitexact.py`：主要回歸測試。
10. `formal/*.sby`：形式驗證。
11. `reports/ppa.md`、`docs/design-decisions.md`、`docs/bug_log.md`：數字與取捨。

## 1. 資料流（文字圖）

```
             AXI4-Lite (s_axil_*)
                   │
             ┌─────▼──────┐  live regs ──(start strobe)──► shadow_regs (303 bits)
             │ axil_regs  │◄── STATUS / counters / AWB sums ◄────────────┐
             └─────┬──────┘                                              │
                   │ gamma port B (AXI 讀寫)                             │
s_axis (RAW10/12)  │                                                     │
  ──► frame_guard ─┼─► blc ─► win5#1 ─► dpc ─┬─► wb ─► win5#2 ─► demosaic ─► ccm ─► gamma ─► csc ─► skid_buffer ─► m_axis (YCbCr/RGB)
      (框架檢查,   │  (1)   (2 行+2 px  (2)  │  (3)  (2 行+2 px    (3)       (4)    (2)     (4)      (1)
       補零, drop) │          +2)            │         +2)                                    │
                   │                         └─► awb_stats (2) ── 雙緩衝 ──────────────────────┘
                   │
  ce  ◄────────────────────────────────── skid_buffer.in_ready（暫存器輸出）
  pipe_empty = (inflight == 0) && !win5#1.busy && !win5#2.busy  ──► frame_guard
```

括號內是各級延遲（`ce` 週期，出自 `docs/notes_top.md`）。輸入像素 k 大約在被接受後 2·(2W+2)+24 個 `ce` 週期出現在 `m_axis`。實測 1080p 背靠背 frame 一張 2,081,310 週期，效率 99.63%（`reports/throughput.csv`）。

全設計資源（`reports/gates/synth_resources.json`）：LUT4 4,342、FF 5,360、DP16KD 28、MULT18X18D 15，latch 0。P&R（`reports/gates/pnr_50mhz.json`）：3/3 seeds 達成 50 MHz，Fmax 80.95 / 83.13 / 79.46 MHz；74.25 MHz 也 3/3 達成（`reports/gates/pnr_74mhz.json`）。

---

## 2. `regmap.py` → `rtl/isp_regs.svh`、`golden/regmap_gen.py`、`docs/regmap.md`

**用途**：暫存器表的單一來源。一個 Python dict 產生 SV localparam、Python dict、Markdown 表和 C header。

**介面**：`REGS = {name: (offset, access, width, reset, description)}`（`regmap.py:19`），access 有 RW（會被 shadow）、RO、W1C、LUT。

**關鍵程式**：
- `regmap.py:81-83`：`emit_sv()` 刻意**不加** include guard。localparam 是 module 範圍的，每個 include 它的 module 都要拿到完整內容。這正是 bug #2：加了 guard 之後，第二個 include 的 module（`isp_top`）什麼定義都沒拿到（`docs/bug_log.md` #2）。

**邊界情況**：`GAMMA_SEL/ADDR/DATA` 不經過 shadow：寫入立即生效，進行中的 frame 每個像素用舊值或新值（每個表項依光柵順序只切換一次），之後的 frame 用新表（`regmap.py` GAMMA_DATA 說明，`dir_gamma_midframe` 測試）。韌體應在 frame 之間寫，沒有硬體保護。

**怎麼驗證**：Verilator lint（bug #2 就是在 elaboration 時抓到的）；`reports/gates/lint.json` 7/7 項乾淨。


---

## 3. `rtl/isp_top.sv` — 頂層整合

**用途**：把所有級串成一條管線，產生全域 `ce`、`pipe_empty`、資料路徑重設與影子暫存器。

**介面**（`rtl/isp_top.sv:18-62`）：`s_axis_*`（16 位元 tdata，只用低 12 位元）、`m_axis_*`（24 位元，UG934 打包）、`s_axil_*`（8 位元位址、32 位元資料）、除錯分接 `dbg_dem_*`（demosaic 輸出）與 `dbg_gam_*`（gamma 輸出）、`irq`（= STATUS.stats_ready）。參數 `MAX_W = MAX_H = 2048`。

**關鍵程式**：
- `rtl/isp_top.sv:75-80`：`dp_rst = rst || (rst_cnt != 0)`。軟體重設會被拉長成 32 週期，這段期間 `ce` 為 1，所以連沒有 reset 的管線暫存器也會被沖掉。
- `rtl/isp_top.sv:124`：`SHW = ... // 303`，影子暫存器總寬度。
- `rtl/isp_top.sv:143-149`：`shadow_regs` 在 `g_start`（frame_guard 接受 SOF）時 latch。
- `rtl/isp_top.sv:163-171`：in-flight 計數器與 `pipe_empty`。guard 送出像素時 +1，像素離開 CSC 時 −1，所以它和中間各級的延遲無關。
- `rtl/isp_top.sv:187`：`s_axis_tready = g_ready`。guard 內部已經用 `ce` qualify 過。
- `rtl/isp_top.sv:279`、`:305`：除錯分接用 drop 旗標閘控，補零的像素不會出現在分接上。
- `rtl/isp_top.sv:320-326`：skid buffer 的 `in_ready` 直接接到 `ce`；`in_valid = f_valid && !f_sb[0]`，drop 像素不推進去。
- `rtl/isp_top.sv:332-345`：模擬斷言：停頓時 `m_axis` 資料穩定、in-flight 不下溢、每次 start 時 `inflight == 0`（`:342`）。

**管線與延遲**：見第 1 節的圖。frame 週期 ≈ W·H + 4W + 40 週期（v1.0 為 +30；LSC 與統計擴充級加了 10）。

**邊界情況**：
- 2x2 這麼小的 frame 比管線還短，所以「只在管線清空時接受 SOF」是必要的不變量（`reports/tradeoffs.md` T6）。
- 軟體重設只重設資料路徑。sticky 錯誤位元、計數器和暫存器檔只由硬體 `rst` 重設（`docs/notes_top.md`）。

**怎麼驗證**：`reports/gates/bitexact.json`（283/283 次、54,876,977 像素位元精確）；`reports/gates/unit_top.json`（Icarus 下 isp_top 2 張 frame 位元精確）；mutation：把 in-flight 計數器從 `pipe_empty` 拿掉，15/15 失敗（`docs/bug_log.md`）。


---

## 4. `rtl/frame_guard.sv` — 輸入 framing 檢查

**用途**：用 x/y 計數器對照 WIDTH/HEIGHT 檢查 SOF/EOL，偵測四種錯誤。錯誤時中止 frame 並補零，讓下游永遠看到完整的 frame。

**介面**（`rtl/frame_guard.sv:19-51`）：輸入 `s_valid/s_data/s_sof/s_eol`、`ce`、`enable`、`pipe_empty`、`cfg_width/height`（live 值，在 start 時 latch）。輸出 `s_ready`、`emit`、`o_valid/o_data/o_drop/o_xodd/o_yodd`、`start`（shadow latch strobe）、`abort`、`err`（one-hot）、`err_sticky`、`in_frame`。

**狀態機**（`rtl/frame_guard.sv:55`）：IDLE、ACTIVE、FILL、HOLD、DROP。

**關鍵程式**：
- `rtl/frame_guard.sv:71-77`：`s_ready`：ACTIVE 時 = `ce`；IDLE/DROP 時 = `ce & enable & pipe_empty`；FILL/HOLD 時 = 0。`s_ready` 不以組合邏輯依賴 `tuser/tdata`。
- `rtl/frame_guard.sv:84-110`：組合式事件解碼，`ev_start_in / ev_start_hold / ev_missing / ev_mid / ev_early / ev_late / ev_pix / ev_fill` 一次最多一個。
- `rtl/frame_guard.sv:112-116`：`start`、`abort`、`err = {mid, missing, late, early}`、`emit`。
- `rtl/frame_guard.sv:118-157`：狀態與計數器更新；`start` 時 latch `wm1/hm1`（`:131-132`）。
- `rtl/frame_guard.sv:159-162`：sticky：`(err_sticky & ~err_clr) | err`。
- `rtl/frame_guard.sv:168`：`o_data <= ev_fill ? 0 : (ev_start_hold ? hold_data : s_data)`。補零與保留下來的 mid-SOF beat。
- `rtl/frame_guard.sv:174-182`：模擬斷言用 `(v & (v-1)) == 0`，不用 `$onehot0`（bug #5：Icarus 12 對串接訊號算錯）。
- `rtl/frame_guard.sv:184-271`：內嵌的 `ifdef FORMAL` 性質。

**管線與延遲**：1 級輸出暫存器。

**邊界情況**：
- `mid_sof`：目前 frame 中止並補零，SOF beat 存入 `hold_data`，管線清空後在 HOLD 狀態開始下一張。
- `early_eol/late_eol`：違規的 beat 丟棄，補零後進 DROP。
- DROP 時 `tready` = `ce & enable & pipe_empty`，而不是規格文字的「tready 為高」。被接受的 beat 集合相同，只有時序不同（`docs/notes_top.md` 的偏差說明）；`formal/frame_guard.sby` 的 `drop_ready` 任務就是用預期失敗來記錄這個差異。
- 被中止 frame 的 AWB 統計直接丟棄。

**怎麼驗證**：`reports/gates/error_injection.json` 32/32 案例（12 個指定 + 20 個隨機），檢查 sticky、計數器、輸出前綴與下一張 frame；`reports/gates/func_coverage.json` 中 32 個 `err_*` bin 全中；line coverage 46/46（`reports/coverage/line_coverage.txt`）；形式驗證見第 21 節。


---

## 5. `rtl/shadow_regs.sv` — 影子暫存器

**用途**：在 `latch`（= frame_guard 的 `start`）時把 live 設定複製到資料路徑使用的 shadow 組。

**關鍵程式**：
- `rtl/shadow_regs.sv:16`：`else if (latch) shadow <= live;`，整個模組其實只有這一行邏輯。
- `rtl/shadow_regs.sv:19-39`：formal：重設後 = RST，latch 後 = 上一拍的 live，否則不變。`f_pv` 必須初始化為 0，這是 bug #7（`docs/bug_log.md`）。

**邊界情況**：正確性完全依賴「latch 時管線是空的」這個不變量，所以真正難的部分在 `pipe_empty`，不在這裡。

**怎麼驗證**：line coverage 4/4；mutation：每週期都 latch，15 次 quick 回歸失敗 10 次（`docs/bug_log.md`）；回歸測試刻意在前一張 frame drain 時寫暫存器（`tb/verilator/run_bitexact.py:238`）。


---

## 6. `rtl/blc.sv` — 黑階校正

**用途**：`x' = max(x − BL[pos], 0) << (12 − RAW_BITS)`，`pos = {y[0], x[0]}`。

**關鍵程式**：
- `rtl/blc.sv:24`：RAW10 只取 `in_data[9:0]`，上面的垃圾位元忽略。
- `rtl/blc.sv:26-31`：依 CFA「位置」（不是顏色）選四個黑階之一。
- `rtl/blc.sv:33-35`：13 位元減法，借位就 clamp 到 0；RAW10 左移 2 位對齊到 u12。

**管線與延遲**：1 級。

**邊界情況**：BL 可以大於滿刻度（回歸測試的隨機設定會產生 0..4095 的 BL，`tb/verilator/run_bitexact.py:95`）；RAW_BITS 只要不是 10 就視為 12；bypass 仍會做左移。

**怎麼驗證**：`reports/oracle_checks.md` (e) BLC 對逐像素迴圈 0 不一致；回歸測試每個輸入 beat 在 RAW_BITS 以上都塞了隨機垃圾（`tb/verilator/run_bitexact.py:186`）。


---

## 7. `rtl/win5.sv` — 5x5 視窗產生器（reflect-101）

**用途**：把像素串流變成 5x5 視窗，四個邊界都做 reflect-101，frame 大小從 2x2 到 2048x2048。這個模組實例化兩次（DPC 前與 demosaic 前）。

**介面**（`rtl/win5.sv:46-68`）：參數 `DW=12, SBW=1, MAXW=2048`；輸入 `ce, width, height, in_valid, in_data, in_sb`；輸出 `out_valid, out_win[25*DW]`、`out_sb`（中心像素的 sideband = drop 旗標）、`out_x/out_y`、`out_sof/eol/eof`、`busy`。tap (dy,dx) 在 `out_win[((dy+2)*5+(dx+2))*DW +: DW]`。

**管線與延遲**：輸出 k 由「消耗輸入 k + 2W + 2 的那個 step」產生，再晚 2 個 `ce` 週期（step → column push → out 暫存器）。最後一個像素進來後，模組自己再跑 2W+2 個 drain step，每個 `ce` 一個。

**關鍵程式**：
- `rtl/win5.sv:83-103`：step 旗標：`in_rows`、`step = ce && step_req`、`emit0`、垂直反射旗標 `v_t0/v_t1/v_b2/v_b1`、`h_is2/w_is2`（N = 2 的特例）。
- `rtl/win5.sv:105-138`：step 座標 `(xs, ys)` 與輸出座標 `(ox, oy)`。
- `rtl/win5.sv:143-160`：4 條 line buffer，同步讀，只在 `step` 時讀。
- `rtl/win5.sv:201-207`：line buffer 串接寫入：`lb0 <- 新列`，`lbk <- lb(k-1)` 的讀值。`push = ce && s1_valid`，寫入必須受 `ce` 控制（mutation 有測這一點）。
- `rtl/win5.sv:218-223`：垂直 reflect mux（3:1 或 2:1）。
- `rtl/win5.sv:235-256`：5 欄 shift register；sideband 取中心列 `rd1`（`:242`）。
- `rtl/win5.sv:266-272`：水平 reflect mux。
- `rtl/win5.sv:305`：`busy = run || s1_valid || s2_valid || out_valid`。

**反射規則**（`docs/notes_window.md`）：中心 c、frame 大小 N，tap d 取自位置 `c + 2 − reflect(c + d, N)`，0 = 最新的列/欄。這個值永遠落在 0..4，所以只需要小 mux，不必額外緩衝。

**邊界情況**：
- N = 2 時反射會重複（索引 −2 → 0、3 → 1）。
- 每列前 2 次 push 屬於上一列的右邊界，drain 結尾也有 2 次虛擬 push；這些欄位永遠不會被 mux 選到。
- 上一張 frame 殘留在 line buffer 的資料也永遠不會被選到。
- 同一週期讀寫位址必不相同（相鄰 step 欄位不同且 W ≥ 2，`rtl/win5.sv:42-45`），所以不需要 bypass 邏輯。

**資源**：每個 win5 用 8 個 DP16KD（4 條 × 2 塊 2048×9），單獨合成 902 LUT4 / 883 FF（`reports/ppa.md`）。

**怎麼驗證**：`reports/gates/unit_window.json`：837 張 frame、124,238 個視窗、約 3.1M taps，0 不一致；118,800 個 tap 做 CFA 奇偶檢查，0 錯；`ce` 在 895,887 週期中有 663,169 週期為低；零間隔 frame 開頭 386 次。mutation 18/18 個非等價 mutant 全抓到（`docs/notes_window.md`）。`reports/gates/oracle_window.json`：孿生的反射索引對 `np.pad` 與獨立 fold 迴圈 0 不一致。


---

## 8. `rtl/dpc.sv` — 缺陷像素校正

**用途**：在第一個 5x5 視窗上，以 8 個同色鄰居的 max/min 判斷缺陷，用 4 個正交鄰居中間兩值的平均修正。

**介面**：`in_win[300]`、`dpc_t`、`bypass`；輸出 `out_pix`、`out_fire`、sideband 與座標。

**管線與延遲**：2 級（`rtl/dpc.sv:16`）。

**關鍵程式**：
- `rtl/dpc.sv:76-86`：四對比較 `(nn,ss)(ww,ee)(nw,ne)(sw,se)`，`mx8/mn8`（`:80-81`），中間值 `mid_a = max(lo1,lo2)`、`mid_b = min(hi1,hi2)`（`:85-86`）。`(nn,ss)` 與 `(ww,ee)` 兩對比較器和 max8/min8 樹共用。
- `rtl/dpc.sv:128-131`：14 位元有號比較，`min8 − T` 可以是負數而不會 wrap。
- `rtl/dpc.sv:134-135`：`corr = (m1 + m2 + 1) >> 1`。
- `rtl/dpc.sv:144`：偵測與修正都用未修正的視窗。

**邊界情況**：
- 距邊界 1 像素時，reflect-101 讓 tap −2 映射回中心像素本身，所以該處的缺陷永遠不會觸發：注入的 19 個中修正 0 個（`reports/tradeoffs.md` T1、`docs/bug_log.md` #11）。
- 暗區的 dead pixel 無法和場景分辨。

**時序**：目前全設計的 Fmax 瓶頸就是這裡的第 1 級：win5#1 輸出暫存器 → 比較器樹 → `s1_mx`，12.0–12.3 ns，其中 4.6–5.0 ns 是邏輯、7.0–7.7 ns 是繞線（`reports/ppa.md`）。拆成兩級即可。

**怎麼驗證**：`reports/gates/unit_window.json` 5,586 次觸發、118,652 次不觸發，0 不一致；`reports/gates/func_coverage.json` 有 DPC 觸發／不觸發 × 邊界／內部 4 個 bin；`reports/dpc_eval.md`：T = 256 時 hot 召回 95.24%、dead 42.01%，誤修正率 0.93%（排除 zone plate 後 0.0627%）；真實影像 2 / 92 / 3,373 次觸發。


---

## 9. `rtl/awb_stats.sv` — AWB 統計

**用途**：DPC 之後、WB 之前，對 R、G（Gr+Gb）、B 各累加 36 位元總和與 22 位元計數，只算 `DARK < v < SAT` 的像素，並做雙緩衝。

**介面**：`in_pix, in_drop, in_xodd/yodd, in_sof/eof, cfa_phase, dark_thr, sat_thr`；輸出 `swap`（1 週期脈衝）、`sum_vis[108]`、`cnt_vis[66]`。

**管線與延遲**：2 級（分類 → 累加）；swap 脈衝在 eof 像素累加後 1 週期。

**關鍵程式**：
- `rtl/awb_stats.sv:33-34`：顏色 one-hot 與門檻判斷。
- `rtl/awb_stats.sv:58-59`：SOF 時清零重新累加，不需要另外的清除訊號。
- `rtl/awb_stats.sv:64`：`do_swap = ce && v1 && eof1 && !(drop1 || (fdrop && !sof1))`。被中止的 frame 不交換 bank。
- `rtl/awb_stats.sv:75`：`fdrop` 記錄「這張 frame 是否出現過 drop 像素」。
- `rtl/awb_stats.sv:77-79`：swap 時複製到可見 bank。

**邊界情況**：在 2048x2048 下，G 計數 2,097,152 需要 22 位元、G 總和需要 33 位元（暫存器有 36），見 `reports/tradeoffs.md` T7。`stats_ready` 與 `stats_overrun` 在 `axil_regs` 中處理（第 15 節）。

**怎麼驗證**：`reports/oracle_checks.md` (e) AWB stats 0 不一致；`reports/gates/awb_loop.json`：2 個場景 × 16 張 frame，RTL 統計與孿生 0 不一致。


---

## 10. `rtl/wb.sv` — 白平衡

**用途**：`min(4095, (x·g[colour] + 128) >> 8)`，g 為 u4.8。

**管線與延遲**：3 級（運算元 → 乘積 → 捨入/clamp）。

**關鍵程式**：
- `rtl/wb.sv:32`：site → 顏色（Gr、Gb 都用 G 增益）。
- `rtl/wb.sv:49`：**明確的 3:1 mux** 選增益。原本的 `gains[col*12 +: 12]` 可變 part-select 會被推論出一個 `$mul`，多吃一個 MULT18X18D（bug #4）。
- `rtl/wb.sv:51`：唯一的乘法器，運算元和乘積都打過暫存器。
- `rtl/wb.sv:37`、`:56`：捨入與飽和。

**怎麼驗證**：`reports/oracle_checks.md` (e) WB 0 不一致；`reports/ppa.md` WB 1 個 MULT18X18D。


---

## 11. `rtl/demosaic.sv` — MHC / bilinear 解馬賽克

**用途**：mode 0 為 Malvar-He-Cutler 5x5，mode 1 為 bilinear（與 OpenCV 位元精確）；bypass 時 R=G=B=中心值。

**管線與延遲**：3 級（成對和 → kernel → 捨入/clamp/site 選擇），見 `rtl/demosaic.sv:17`。

**關鍵程式**：
- `rtl/demosaic.sv:6-9`：四個 kernel（×16）：kg、kh、kv、kd。
- `rtl/demosaic.sv:79-100`：第 1 級成對和；`c10 = 8c + 2c`、`c12 = 8c + 4c` 用移位相加（`:98-99`）。
- `rtl/demosaic.sv:129`：`s1_site = {y[0]^phase[1], x[0]^phase[0]}`。
- `rtl/demosaic.sv:150-155`：kernel 的 shift-add 樹，20 位元二補數。
- `rtl/demosaic.sv:156-159`：bilinear 的 `+2 >> 2`、`+1 >> 1`。
- `rtl/demosaic.sv:59-68`：`rnd_clamp`：`(k + 8) >>> 4` 後 clamp 到 [0, 4095]。
- `rtl/demosaic.sv:218-223`：依 site 選 R/G/B；`:224` bypass。

**邊界情況**：.5 的 tie 一律進位（孿生也是如此）；負值 clamp 到 0、超過 4095 飽和。

**資源**：0 MULT18X18D、799 LUT4（`reports/ppa.md`）。

**怎麼驗證**：`reports/gates/oracle_mhc.json`：14,923,140 個內部樣本、非 tie 不一致 0；`reports/gates/oracle_demosaic.json`：bilinear 對 OpenCV 22,766,004 樣本 0 不一致；`reports/gates/rtl_opencv.json`：RTL 的 `dbg_dem` 在 13/13 張 frame 等於 OpenCV（內部）；`reports/quality.md`：平均 PSNR MHC 27.62 dB、bilinear 26.45 dB。


---

## 12. `rtl/ccm.sv` — 色彩校正矩陣

**用途**：`out_i = clamp((Σ c_ij·in_j + 512) >>> 10, 0, 4095)`，c 為 s16 Q10。

**管線與延遲**：4 級（運算元 → 9 個乘積 → 兩級加法樹 → clamp）。

**關鍵程式**：
- `rtl/ccm.sv:56`：`p = a * c`，13 位元有號 × 16 位元有號，剛好放進一個 MULT18X18D。
- `rtl/ccm.sv:68-69`：加法樹第 1 層：`pa + pb`、`pc + 512`（捨入常數在這裡加，不多一級）。
- `rtl/ccm.sv:70`：`clamp12(st)`；bypass 走 3 級延遲線 `d3`。
- `rtl/ccm.sv:39-45`：`>>> 10` 後依符號位與高位元 clamp。

**邊界情況**：極端係數（±32768）會讓兩個方向都飽和，回歸測試有 25% 機率用這種 CCM（`tb/verilator/run_bitexact.py:101-102`）。

**怎麼驗證**：`reports/oracle_checks.md` (e) CCM（隨機 s16）0 不一致；`reports/tradeoffs.md` T3：Q10 與浮點 CCM 的平均 dE00 差距在 0.074 以內；列和保持時灰階 dE00 = 0.0。


---

## 13. `rtl/gamma.sv` — Gamma LUT

**用途**：R、G、B 三張 4096×8 查表；port A 給管線讀，port B 給 AXI 讀寫。bypass 為 `in >> 4`。

**管線與延遲**：2 級：EBR 同步讀（`dout_a`）→ 輸出暫存器 `out_rgb`。注意檔頭註解 `rtl/gamma.sv:4` 仍寫「Latency 1」，那是加輸出暫存器之前的舊註解；實際延遲以 `rtl/gamma.sv:51`（`v0 → out_valid`）和 `docs/notes_top.md` 的 2 為準。

**關鍵程式**：
- `rtl/gamma.sv:56`：`out_rgb <= byp_r ? shr_r : lut_q;`。這就是 P&R 之後加的暫存器，切斷了「EBR clock-to-out → bypass mux → CSC 乘法器」的路徑（bug #3）。
- `rtl/gamma.sv:62`：AXI 讀資料依 `sel_r` 選表。
- `rtl/gamma.sv:67-89`：`gamma_ram`：一個寫埠（B），兩個同步讀埠（A、B），read-before-write。
- `rtl/gamma.sv:83-84`：port B 寫與讀；`:87`：port A 讀，受 `ce_a` 控制。

**記憶體模式**：以容量計每張表 2 個 DP16KD，但 1W2R 會被 Yosys 0.33 實作成兩份，所以每張 4 個、共 12 個（`reports/tradeoffs.md` T4）。一半是為了 AXI 讀回。刻意不寫第二個寫埠。

**邊界情況**：gamma 表沒有 shadow，frame 進行中寫入沒有硬體保護；一般回歸測試在換 gamma 表前會先 SYNC，另有 `dir_gamma_midframe` 專門在 frame 進行中改寫整張 G 表，逐像素檢查「舊值或新值、每個表項只切換一次」。模擬時 RAM 初值為 0，所以測試一開始都要載入表。

**怎麼驗證**：`reports/oracle_checks.md` (f) sRGB LUT 與浮點公式最大差 0.4996 code、單調；回歸測試每次用隨機 gamma 表（`tb/verilator/run_bitexact.py:68-82`）；cocotb 測試用 port B 抽樣讀回（`tb/cocotb/test_awb_loop.py:60-63`）。


---

## 14. `rtl/csc.sv` — BT.601 色彩空間轉換

**用途**：BT.601 全範圍 YCbCr，等同 `cv2.COLOR_RGB2YCrCb`；mode 1 或 bypass 時 RGB 直通。輸出依 UG934 打包：YCbCr 為 `{Cr, Cb, Y}`，RGB 為 `{R, B, G}`。

**管線與延遲**：4 級：三個 luma 乘積 → Y → 兩個色差乘積 → clip/打包。

**關鍵程式**：
- `rtl/csc.sv:25`：`pg1` 22 位元。255·9617 = 2,452,335 需要 22 位元，原本 21 位元是 bug #1。
- `rtl/csc.sv:40`：`ysum`，+8192 捨入後取 `[21:14]`。
- `rtl/csc.sv:46-53`：說明為什麼下限 clip 永遠不會作用（bug #8 的死碼），所以 `clip8` 只做上限。
- `rtl/csc.sv:66`、`:73`：乘法器（CSC 共 5 個 MULT18X18D）。
- `rtl/csc.sv:78`：模式選擇與打包。

**怎麼驗證**：`reports/gates/oracle_csc.json`：孿生在 2^24 種顏色上 0 不一致；`reports/gates/rtl_opencv.json`：RTL `m_axis` 等於 `cv2.cvtColor(dbg_gam)`，42,313,373 / 42,313,373 像素。


---

## 15. `rtl/skid_buffer.sv` — 輸出 skid buffer

**用途**：2-entry FIFO，`in_ready` 是暫存器輸出，並當作全域 `ce`。

**關鍵程式**：
- `rtl/skid_buffer.sv:27-28`：`push = in_valid & in_ready`、`pop = out_valid & out_ready`。
- `rtl/skid_buffer.sv:30-34`：`count_next`。
- `rtl/skid_buffer.sv:44`：`in_ready <= (count_next <= 1)`，用「本週期 push/pop 之後」的佔用量計算。
- `rtl/skid_buffer.sv:49-59`：資料路徑；push 且 pop 只可能發生在 count = 1（`:55-57`）。
- `rtl/skid_buffer.sv:63-69`：模擬斷言。
- `rtl/skid_buffer.sv:71-123`：內嵌 formal：anyconst 第 N 個 beat 必須是第 N 個輸出、資料相同；停頓時 valid 保持、資料穩定。

**邊界情況**：`tready` 一直為 1 時 count ≤ 1，`ce` 一直為 1，吞吐量滿速。原本 count = 2 時同時 push 和 pop 的分支不可能到達，已移除（bug #8）。

**怎麼驗證**：`reports/gates/unit_top.json` 的 skid scoreboard（Icarus）；line coverage 16/16；形式驗證見第 21 節。


---

## 16. `rtl/axil_regs.sv` — AXI4-Lite 暫存器

**用途**：8 位元位址、32 位元資料的暫存器檔；STATUS（W1C）、計數器、AWB 統計讀取、gamma port B。

**關鍵程式**：
- `rtl/axil_regs.sv:97-100`：AW 與 W 各自獨立接受，一次只允許一筆未完成的寫入；`do_wr = aw_have && w_have`。
- `rtl/axil_regs.sv:103-105`、`:141`：byte strobe 合併。
- `rtl/axil_regs.sv:199-200`：CTRL 寫入；`soft_reset` 自清為 1 週期脈衝。
- `rtl/axil_regs.sv:229`、`:236`：寫 GAMMA_DATA 時位址自動加一，且需要 `wstrb[0]`。
- `rtl/axil_regs.sv:260-261`：`stats_ready`：swap 設定，優先於同時發生的 W1C ack。
- `rtl/axil_regs.sv`（STATUS 區塊）：`stats_accept = !stats_ready | 同週期 ack`；不接受時可見 bank 凍結並設 `stats_overrun`；`soft_abort`（STATUS[5]）：soft reset 打斷進行中的 frame。
- `rtl/axil_regs.sv:275`、`:336-349`：讀取固定 2 週期內部延遲，因為 gamma port B 是同步 RAM。
- `rtl/axil_regs.sv:352-363`：模擬斷言：回應未被接受前保持。

**邊界情況**：未對應的位址讀回 0、回應永遠 OKAY；GAMMA_ADDR 寫滿 4096 次會繞回 0（cocotb 有檢查，`tb/cocotb/test_awb_loop.py:59`）。

**怎麼驗證**：line coverage 162/162；`reports/gates/awb_loop.json` 的 `axil_regs_unit`：93 項檢查、76 次寫、97 次讀全部通過；Verilator harness 的 AXI master 隨機延遲 AW/W、RREADY 70%（`tb/verilator/harness.cpp:106-116`）。


---

## 17. `rtl/pnr_wrapper.sv` — P&R 測試外殼

**用途**：讓整個 `isp_top` 可以合成與 P&R，卻只用 6 個 I/O。所有輸入由 4 個 32 位元 LFSR 驅動（包括 AXI-Lite，讓暫存器檔和 gamma port B 保持活躍），所有輸出打暫存器後 XOR 摺到 4 個腳位，避免被最佳化掉（`rtl/pnr_wrapper.sv:1-5`、`:14-27`）。

**怎麼驗證**：`reports/gates/synth_resources.json`（DP16KD 必須剛好 28、無 latch、無 LUT-RAM）；`reports/ppa.md` 的 P&R 表。


---

## 18. `golden/isp_ref.py` — 位元精確數位孿生

**用途**：每一級都是一個 int64 NumPy 函式，整條鏈是它們的組合。它是 RTL 的規格，也是所有測試的期望值來源。

**關鍵程式**：
- `golden/isp_ref.py:32-34`：`_chk` 強制 int64，避免 NumPy 2 對 uint8/uint16 的運算悄悄溢位。
- `golden/isp_ref.py:73-79`：`site_map`，和 RTL 相同的 XOR 公式。
- `golden/isp_ref.py:92-110`：`reflect101_index` 與 `Win5`（`np.pad(mode='reflect')`）。
- `golden/isp_ref.py:116-126`：BLC；`:133-147`：DPC（用 `np.sort` 取中間兩值，RTL 用 4 個比較器，兩者等價）；`:150-158`：AWB 統計並斷言位元寬度。
- `golden/isp_ref.py:173-204`：demosaic，kernel 與 RTL 註解逐字相同。
- `golden/isp_ref.py:207-221`：CCM 用 `einsum`；gamma 查表。
- `golden/isp_ref.py:224-229`：`csc_ycrcb` = OpenCV 公式。
- `golden/isp_ref.py:240-247`：UG934 打包。
- `golden/isp_ref.py:253-268`：`run_chain`，回傳每個分接點。
- `golden/isp_ref.py:277-349`：`guard_stream`，frame_guard 的串流層級模型（錯誤注入與形式驗證參考模型的來源）。
- `golden/isp_ref.py:352-358`：被中止 frame 只期望前 `n_valid` 個 beat。

**怎麼驗證**：`reports/oracle_checks.md` 全部 (a)–(f) 通過；`reports/quality.md`：整數孿生與浮點管線的 PSNR 平均 58.43 dB、最低 56.95 dB，接近純 8 位元捨入的 58.9 dB。


---

## 19. `golden/awb_fw.py` — Gray-world 韌體

**用途**：cocotb 閉迴路與 Python 孿生共用的韌體，純整數運算。

**關鍵程式**：
- `golden/awb_fw.py:16-18`：`target = clamp(((SumG·N_c) << 8) // (Sum_c·N_G), 256, 4095)`。
- `golden/awb_fw.py:21-25`：任何總和或計數為 0 就保持原增益。
- `golden/awb_fw.py:28-35`：`g += (t − g) >> 1`，G 固定 256。
- `golden/awb_fw.py:38-44`：`fixed_point` 的 docstring 說明從下方逼近會停在目標 −1 LSB（bug #9）。

**怎麼驗證**：`reports/quality.md` AWB 一節：從 256 起 8–9 張 frame 收斂；`reports/gates/awb_loop.json`：RTL 閉迴路的增益序列與孿生完全相同。


---

## 20. `tb/verilator/harness.cpp` + `tb/verilator/run_bitexact.py` — 主要回歸測試

**用途**：`run_bitexact.py` 產生測試向量（輸入 beat、暫存器寫入含 gamma 表、孿生算出的期望 `m_axis` 與兩個除錯分接、期望的 STATUS/計數器/AWB 統計），再在 Verilator 編譯的 `harness.cpp` 上執行並寫出 gate。

**harness.cpp 關鍵程式**：
- `tb/verilator/harness.cpp:5-21`：命令語言（CFG、RST、W/WS/R、S/E/TD/TG、WAITIN、SYNC…）。
- `tb/verilator/harness.cpp:78-91`：五種 TREADY profile；bursty 為 64–575 週期 ready 後停 64 週期。
- `tb/verilator/harness.cpp:106-116`：AXI-Lite master，AW/W 隨機延遲 0–2 週期，RREADY 70%。
- `tb/verilator/harness.cpp:150-231`：`tick()`：在時脈邊緣前取樣握手，邊緣後比對 `m_axis`、`dbg_dem`、`dbg_gam`。
- `tb/verilator/harness.cpp:350-351`：通過條件：無不一致、無多餘 beat、所有佇列清空。

**run_bitexact.py 關鍵程式**：
- `tb/verilator/run_bitexact.py:85-118`：`random_cfg`：BL 可超過滿刻度、DPC_T 含 0 與 4095、25% 極端 CCM、隨機 gamma、25% RGB 模式。
- `tb/verilator/run_bitexact.py:121-130`：OpenCV 設定（BLC = 0、DPC bypass、WB unity、bilinear）。
- `tb/verilator/run_bitexact.py:183-192`：RAW_BITS 以上塞垃圾位元。
- `tb/verilator/run_bitexact.py:231-250`：`set_cfg`：在前一張 frame drain 時寫暫存器，測試 shadow（`:238`）；換 gamma 表前先 SYNC（`:235-236`）。
- `tb/verilator/run_bitexact.py:720-765`：`check_opencv`：`dbg_dem` 內部對 `cv2` Bayer→RGB（`:756`），`m_axis` 對 `cv2` RGB2YCrCb（`dbg_gam`）。
- `tb/verilator/run_bitexact.py:853-880`：功能覆蓋率 bin 與 gate。

**怎麼驗證（數字）**：`reports/gates/bitexact.json` 283/283、54,876,977 像素、87 種合成尺寸（含 2048x2048）、36 次真實 RAW（160x120、640x480、1920x1080，四種 phase）、14 次指定邊角測試，執行時間 39.2 s；`reports/gates/error_injection.json` 32/32；`reports/gates/func_coverage.json` 126/126；`reports/gates/rtl_opencv.json`；`reports/gates/line_coverage.json` 100%（443/443，194 次執行）；`reports/bitexact_matrix.csv` 的 profile 分布為 always 78 / p90 65 / p50 68 / p10 45 / bursty 52。


---

## 21. `tb/cocotb/test_awb_loop.py` — AWB 韌體閉迴路

**用途**：在 Icarus 上用 cocotb 跑「RTL 統計 → Python 韌體 → AXI 寫增益 → 下一張 frame」的閉迴路，每張 frame 都和孿生比對。

**關鍵程式**：
- `tb/cocotb/test_awb_loop.py:36-40`：重設要等 40 週期，因為資料路徑重設被拉長到 32 週期。
- `tb/cocotb/test_awb_loop.py:43-64`：載入設定並讀回；載入三張 gamma 表，檢查 GAMMA_ADDR 繞回 0，抽樣讀回。
- `tb/cocotb/test_awb_loop.py:67-72`：RAW_BITS 以上塞垃圾位元。
- `tb/cocotb/test_awb_loop.py:91`：輸入 TVALID 90%，TREADY 為 Markov 模型（on 平均 24、off 平均 3）。
- `tb/cocotb/test_awb_loop.py:118-135`：韌體步驟：輪詢 STATUS → 讀計數器與統計 → W1C ack → `awb_update` → 寫 WB_GAIN → 讀回。
- `tb/cocotb/test_awb_loop.py:149-170`：檢查 STATUS/irq、計數器、統計、增益、每個輸出 beat。
- `tb/cocotb/test_awb_loop.py:178-180`：最後一張 frame 之後不得有多餘 beat。

**怎麼驗證（數字）**：`reports/gates/awb_loop.json`：2 個場景（合成 ColorChecker 3200K→6500K、真實 Indoor1 加人工色偏）× 16 張 160x120 frame，每場景 307,200 beats，stats/gains/beats/status/counters 不一致全為 0；光源切換後分別 8 張、7 張收斂；TREADY duty 0.889。`reports/awb_convergence.csv` 有逐 frame 的數值。


---

## 22. `formal/skid_buffer.sby`、`formal/frame_guard.sby` — 形式驗證

**用途**：用 SymbiYosys 對兩個控制性最強的模組做性質證明。

**skid_buffer**（`formal/skid_buffer.sby`，wrapper 為 `formal/skid_buffer_props.sv`）：
- 任務（`formal/skid_buffer.sby:7-23`）：`bmc`（smtbmc z3，深度 24）、`prove`（abc pdr，無界）、`kind`（z3 k-induction，深度 8）、`cover`（深度 16）、`emb_bmc`（連同 RTL 內嵌的 formal 區塊，深度 20）。
- 性質：由 solver 挑一個 push 標記（`formal/skid_buffer_props.sv:58` 的 anyseq），該 beat 必須在它前面的 beat 都離開時才離開、資料相同，等於「不遺失、不重複、不亂序、不損毀」；佔用量 ≤ 2、`in_ready == (occ <= 1)`（`:96-100`）；停頓時 valid 保持、資料穩定（`:113-114`）。

**frame_guard**（`formal/frame_guard.sby`，wrapper 為 `formal/frame_guard_props.sv`）：
- 用 `chparam -set MAX_W 8 -set MAX_H 8` 縮小狀態空間（`formal/frame_guard.sby:51`）。
- 兩個獨立模型：(M) `guard_stream` 的 beat 層級參考模型，預測每個事件並比對 ERRORS/FRAMES_IN/FRAMES_DROPPED；(O) 輸出 frame 監看器，檢查每張 frame 剛好 W·H 像素、只在管線清空時開始、補零像素是被中止 frame 的後綴（`formal/frame_guard_props.sv:4-21`）。
- 任務：`bmc` 深度 24、`prove`（abc pdr）、`cover` 深度 40、`emb_bmc` 深度 20，以及兩個**預期失敗**的任務：`rst_quiet`（重設期間的行為）和 `drop_ready`（規格寫「DROP 時 tready 為高」，RTL 不是）（`formal/frame_guard.sby:29`、`:32`）。
- `frame_guard` 的 smtbmc 用 `--unroll`，因為 z3 4.8.12 不這樣做光解析就要幾分鐘、數 GB 記憶體（`formal/frame_guard.sby:9-10` 的註解；`docs/notes_top.md` 也提到深度 16 時超過 7 GB）。

**結果**：請見 `reports/gates/formal.json`。`docs/notes_top.md` 記錄 RTL 內嵌 hook 的 abc pdr 結果為 PASS（skid buffer、frame_guard、shadow_regs）。mutation：guard 的 x 計數器 off-by-one 會讓 pdr 證明失敗（`docs/bug_log.md`）。


---

## 23. 文件一致性（已修正的落差）

導讀撰寫時發現的幾處舊敘述，整合時已全部修正：frame 週期公式改為 `W·H + 4W + 30`（gamma 加輸出暫存器後多 1 週期，與 `reports/throughput.csv` 實測一致）；`rtl/gamma.sv` 註解改為 Latency 2；`isp_top.sv`／`axil_regs.sv` 的 include guard 註解已更新；`reports/ppa.md` 的討論段落與表格一致（74.25 MHz 3/3 seeds 達成）；`docs/design-decisions.md` §4、§5 改寫為「修正前 62.79–66.46 MHz、修正後 82.99–84.31 MHz」。
