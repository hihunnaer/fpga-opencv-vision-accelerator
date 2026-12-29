# fast-brief-engine 程式碼導覽

這份文件按模組逐一走過 `rtl/` 的每個檔案，逐一說明下列內容：每個模組的用途、介面、關鍵 `always` 區塊（附 `檔案:行號`）、時序（LAT、pin）、「為什麼這樣設計」的考量，以及常見陷阱。後半部是驗證架構與執行方式、5 分鐘白板講解順序，以及 pin 域的 ASCII 時序圖。第 7 節是 v2（`fbe_top_v2`：影像金字塔、方向、steered BRIEF）的逐層資料路徑導覽。

> 數字一律來自最近一次 `make all` 產生的 `build/reports/*.json`、`build/reports/*.md`，或 `build/` 下的 log（Verilator 5.020、Yosys 0.33、nextpnr-ecp5 0.6、OpenCV 5.1.0）。沒量過的會直接寫「未量測」。行號以目前定版的 RTL 為準；RTL 之後若再修改，行號需要重新核對。

---

## 0. 一句話與整體方塊圖

**一句話：** 8-bit 灰階 AXI4-Stream 影像進來，每個時脈處理一個像素，輸出 FAST-9/16 + 3×3 NMS 的關鍵點，加上 256-bit BRIEF 描述子。關鍵點和 OpenCV 5.1.0 `cv2.FastFeatureDetector` **逐位元相同**（bit-exact）。系統 parity gate 的驗證方式如下（`build/reports/parity.json`）：
- 18 種設定 × 200 張，共 **3,600 張**影像，RTL 輸出直接和 cv2 比對；
- 另外 720 次 DESC_EN=1 的重跑，和 golden 逐 beat 比對；
- 全部 4,320 次執行共 3,641,478 個關鍵點，0 張不一致。

完整版在 ECP5-85F、速度等級 -6 上有過 75 MHz：P25 是 84.0 MHz，P31 是 86.7 MHz（`synth.md`）。

```
               AXI4-Lite ──► fbe_regs (設定在 SOF 時 shadow；狀態／錯誤暫存器)
                                  │cfg_*
s_axis (8b) ─► fbe_ingress ──► raster 暫存器 ─┬─► fbe_fast_nms ──kp──► [DK 延遲] ─► 准入邏輯 ─► kp FIFO (fbe_fifo, 1024)
 (skid buffer、         (adv_q, pix_q,        │                                      (MAX_KP / LIMIT 丟棄計數)     │ pop = BRIEF 視窗中心到達
  協定檢查、padding)    px_q, py_q, clr_q)    └─► fbe_brief ──desc──► [DB 延遲] ────────────────────────────────────┤
                                                                                                                     ▼
                                                   輸出 FIFO (fbe_fifo, 512 × {header, 256-bit desc}) ─► fbe_out (1 或 5 beats) ─► m_axis (64b)
```

另外有一個獨立的延伸模組 `fbe_match`（硬體 Hamming 2-NN 比對器），它吃 `fbe_top` 的輸出串流，不在 `fbe_top` 階層內。

---

## 1. 核心觀念：pin 域（pixel-clocked）

先講清楚這個觀念，後面每個模組都會用到（`docs/spec.md` 第 2 節）。

- ingress 把 AXI 影像轉成 **padded raster**：`Wp = W + 16`、`Hp = H + 1`。每列後面補 16 個虛擬像素（值為 0），整張影像最後補 1 列。虛擬像素是在 `s_axis_tready = 0` 的期間由核心自己插入的。
- 整條資料路徑只有一個推進訊號 `adv`。`adv=1` 代表「這個時脈呈現了一個 padded-raster 位置」。所有資料路徑暫存器**只在 `adv=1` 時更新**。
- 線性 pin 索引 `p = py*Wp + px`。每一級的內容都是 pin 索引的純函數，跟 AXI 兩端怎麼停頓（stall）無關。
- 各級的管線延遲用「pin」來算（`LAT`），不是用時脈數。時脈數 ≥ pin 數（有 stall 時會多）。

**為什麼這樣做：**
1. 隨機 TVALID/TREADY 測試從此變成「正確性檢查」，而不是 flaky 的來源：stalls gate 跑了 4 個 seed × 7 種 stall 組合 × 10 張影像，共 280 張，0 個不一致（`stalls.json`）。
2. 7×7、3×3、5×5、25×25/31×31 這些視窗運算子在列尾和影像尾都需要「往後看」。補 padding 後，管線自然被沖出來，不需要任何邊界特例邏輯。
3. 有效性只由座標判斷，所以上一張影像或被中止影像殘留在 line buffer 裡的資料永遠不會影響結果。

**代價：** 每列多 16 個 pin。1280 寬時是 1.25%，160 寬時是 10%（`docs/design-decisions.md` §2）。

---

## 2. 逐模組導覽

### 2.1 `rtl/fbe_top.sv`：頂層、延遲對齊、准入與擷取

**用途：** 把所有子模組接起來，並負責三件事：(1) FAST 與 BRIEF 兩條路徑的延遲對齊；(2) 關鍵點准入（MAX_KP、FIFO limit）；(3) 描述子在「視窗中心剛好到達」那個 pin 被擷取。

**參數：** `MAX_W=1280, MAX_H=1024, PATCH=25|31, KP_FIFO_DEPTH=1024, BRIEF_EN=1`（`fbe_top.sv:22-28`）。`BRIEF_EN=0` 是只有 FAST 的版本，不會產生 BRIEF、kp FIFO 和描述子路徑。

**介面：** AXI4-Stream 影像輸入（`tuser[0]=SOF`、`tlast=EOL`）、64-bit AXI4-Stream 輸出（footer 拉 `tlast`）、AXI4-Lite、`irq_frame_done`（`fbe_top.sv:29-60`）。

**關鍵程式碼：**

| 行號 | 內容 | 要講的重點 |
|---|---|---|
| `fbe_top.sv:64-78` | `FAST_LAT=7`、`BRIEF_LAT=5`、`L = max(...) = 7`、`DK = L-FAST_LAT = 0`、`DB = L-BRIEF_LAT = 2`、`PRE0 = R+2+L` | 兩條路徑都補到同一個 L。FAST 比較慢，所以延遲暫存器加在 BRIEF 那條（2 級 × 256 FF）。 |
| `fbe_top.sv:80-95` | 只在模擬時做的參數檢查（`$fatal`） | PATCH 只能是 25/31，11-bit 座標要放得下 `MAX_W+16`。 |
| `fbe_top.sv:147-162` | **raster 暫存器**：`adv_q/pix_q/px_q/py_q/clr_q` | ingress 的輸出先打一拍再送進子模組。在 pin 域裡延遲不變，只是整體往後平移一個時脈，目的是時序收斂。 |
| `fbe_top.sv:166-172` | 每張影像的常數 `k_wpm1`、`k_xhi`、`k_yhi` 用暫存器算 | 避免在比較路徑上做減法。 |
| `fbe_top.sv:186-191`、`:260-265` | `u_fast.LAT != FAST_LAT`、`u_brief.LAT != BRIEF_LAT` 時 `$fatal` | 子模組改 LAT 但頂層忘了改，模擬會直接停下來，不會默默算錯。 |
| `fbe_top.sv:193-227` | DK 延遲鏈（目前 DK=0，走 `g_kd0` 直接連線） | 只有 valid 位元需要 reset/clr，資料位元不用。 |
| `fbe_top.sv:236-241` | `det / rej_max / rej_fifo / accept / kq_push / direct_wr` | 准入規則：先檢查 MAX_KP，再檢查 FIFO count ≥ LIMIT。**count 是推入那個時脈開始時的暫存器值**，同時脈的 pop 不會釋放空間。 |
| `fbe_top.sv:248-249` | `h_dv`：描述子有效區 `R+2 ≤ x ≤ W-3-R`（y 同理） | header 的 `desc_valid` 只由座標決定。 |
| `fbe_top.sv:255-259` | `fbe_brief` 實例，包含 `.cfg_w(cfg_w)` | BRIEF 需要 cfg_w 來算 line buffer 的提前讀位址（bug #11 的修正）。 |
| `fbe_top.sv:267-283` | DB 延遲鏈（描述子路徑） | 只在 `adv_q` 時移位。 |
| `fbe_top.sv:286-305` | **中心追蹤器** `pre / cx / cy` | 不用乘法器算 `p - D`：先倒數 `PRE0 = R+2+L` 個「列 ≥ R+2」的 pin，之後 `(cx,cy)` 就從 (0,0) 開始依 raster 順序前進。 |
| `fbe_top.sv:307-310` | `hit`、`pop_frame`、`pop_drain` | FIFO 頭的 (x,y) 等於目前中心時 pop，並擷取描述子。影像結束後進 DRAIN，剩下的項目以零描述子依序清空。 |
| `fbe_top.sv:312-317` | kp FIFO：`fbe_fifo #(WIDTH=30, DEPTH=KP_FIFO_DEPTH)` | 每個項目存 {score, y, x}。 |
| `fbe_top.sv:322-327` | 模擬斷言「錯過擷取點」 | FIFO 頭的位置如果已經被中心走過，代表延遲不對齊。這個斷言曾經抓到 bug #1（見 `docs/bug_log.md`）。 |
| `fbe_top.sv:342` | `drain_done = (kq_count==0) && !adv_q` | DRAIN 結束條件。 |
| `fbe_top.sv:351-366` | 輸出 FIFO 項目多工器：footer > pop > direct | 項目格式是 {has_desc, word0, desc[255:0]}，共 321 bits。 |
| `fbe_top.sv:372-377` | 輸出 FIFO：`DEPTH=512, AF_MARGIN=OUT_AF=4` | almost_full 是暫存器輸出（晚 1 拍），寫入又比 adv 晚 1 拍（raster 暫存器），所以至少需要 margin 3，實際用 4。 |
| `fbe_top.sv:399-413` | 每張影像的計數器 | SOF 時清零。footer 裡是 20-bit 飽和值。 |

**時序：** 關鍵點 k 在 pin `lin_k + 4*Wp + 4 + L` 推入 FIFO，在 pin `lin_k + (R+2)*(Wp+1) + L` pop／擷取描述子（`docs/spec.md` §5.2）。兩邊用**同一個 L**，所以 FIFO 佔用量和 L 無關，golden 的 `admit()` 不需要知道 L。

**被問「為什麼」：**
- 為什麼要 FIFO？NMS 找到關鍵點時，視窗中心落後約 4 列；BRIEF 視窗中心要落後 R+2 列（P25 是 14 列）才算得出描述子。中間差 (R-2)·(Wp+1) 個 pin，W=640 時約 6,570 個 pin，這段期間關鍵點必須先存起來。
- 為什麼 FIFO 滿了是丟棄而不是停住輸入？因為能讓 FIFO pop 的只有「輸入前進」（中心往前走）。停住輸入的話 FIFO 永遠不會 pop，會 deadlock。丟棄有計數，而且是決定性的：drops gate 共 93,620 個丟棄，RTL 與 golden 完全一致（`drops.json`）。

**陷阱：**
- 改子模組 LAT 時，頂層的 `FAST_LAT/BRIEF_LAT` 一定要一起改（有 `$fatal` 保護）。BRIEF_LAT 如果超過 7，L 會變大，DK 也會變成非零，PADX=16 能吸收的範圍也要重新確認（padding 要涵蓋幾何延遲 4 加上 LAT）。
- `cfg_*` 只在 SOF 改變，所以 `k_*` 晚一拍沒關係（`fbe_top.sv:164-165` 的註解）。

---

### 2.2 `rtl/fbe_ingress.sv`：AXI 輸入、協定檢查、padding 產生

**用途：** AXI4-Stream slave。內含 2-entry skid buffer、狀態機 `WAIT_SOF → START → FRAME → DRAIN → FOOTER`（錯誤時是 `FRAME → ABORT → FOOTER(0xE)`），以及 padded raster 的座標產生。

**介面：** `s_axis_*`、`live_cfg_ok / cfg_w / cfg_h`、`stall`（輸出 FIFO almost full）、`drain_done`、`footer_room`。輸出 `adv / pix / px / py / sof / clr / flush / in_drain / footer_push / footer_abort / err_set`（`fbe_ingress.sv:34-69`）。

**關鍵程式碼：**

| 行號 | 內容 | 重點 |
|---|---|---|
| `fbe_ingress.sv:78-108` | skid buffer `e0/e1/scnt`；`s_axis_tready = !scnt[1]`（第 89 行） | tready 是暫存器位元，沒有從 tvalid/tuser/tlast 過來的組合路徑，這是為了時序。協定判斷都在 skid 頭（`hv/hd/hu/hl`）上做。 |
| `fbe_ingress.sv:117-124` | 位置旗標 `rx, ry, xe, xl, yl, org`；`pix = real_pos ? hd : 0` | 虛擬位置的像素值是 0。 |
| `fbe_ingress.sv:140-156` | WAIT_SOF | `tuser=0` 的 beat 直接丟掉，並設定 ERR_NO_SOF（如果是在丟棄被中止影像的尾巴，就是「quiet」模式，不設）。合法的 SOF beat **在這裡不消耗**：先 shadow 設定，下一拍 START 送出 `clr`，然後在 FRAME 狀態把它當成像素 (0,0) 消耗，所以 `clr` 和 `adv` 不會同時出現。W/H 不合法時：消耗這個 beat、設 ERR_CFG，然後送出 0xE footer。 |
| `fbe_ingress.sv:161-183` | FRAME | 真實位置要等 beat 進來；虛擬位置一律可用：`adv = !stall`（第 179 行）。早到的 SOF 會 abort，而且**這個 beat 不消耗**，留給下一張影像當 SOF（第 163-165 行）。EOL 太早或太晚也會 abort（第 168-173 行）。 |
| `fbe_ingress.sv:184-198` | DRAIN / ABORT / FOOT | ABORT 只維持 1 拍：送出 `clr` 和 kp FIFO `flush`。FOOT 會等輸出 FIFO 有空間才推 footer。 |
| `fbe_ingress.sv:204-249` | 座標與旗標的循序邏輯 | `xe/xl/yl` 都是事先算好的暫存器，跟著 px/py 一起更新，所以 `adv` 只取決於幾個旗標位元。 |
| `fbe_ingress.sv:253-260` | 每張影像的常數在 START 時計算 | `k_wm2 = W-2`、`k_wpm2 = Wp-2` 等等。 |

**時序：** 沒有 stall 時，每個時脈 1 個 pin。輸出 `adv` 是組合邏輯，但頂層會先用 raster 暫存器打一拍。

**被問「為什麼」：**
- 為什麼錯誤時要 abort 而不是想辦法修補？協定錯誤之後，影像的幾何關係已經不可信，abort 能保證「被中止影像的輸出一定是 golden 串流的前綴」，而且下一張影像一定能重新同步。errors gate 注入 7 種錯誤，共 756 張影像，其中 252 張重新同步後的影像全部 bit-exact（`errors.json`）。
- 為什麼要 skid buffer？讓 `tready` 從暫存器出來，這是 bug #3 之後頂層重構的一部分。目前 FAST-only 的真實頂層在 -6 是 89.7 MHz（`synth.md`）。

**陷阱：** 早到 SOF 的 beat 不能消耗，否則下一張影像會少掉 (0,0)。「quiet」丟棄的規則很容易寫錯，review 時曾經用 mutation 確認系統 gate 抓得到（`docs/bug_log.md` 的 sensitivity 段落）。coverage 唯一沒打到的 ingress 行是 `fbe_ingress.sv:194`（FOOT 狀態裡「輸出 FIFO 滿、footer 要等」的分支，`coverage.json`）。

---

### 2.3 `rtl/fbe_regs.sv`：AXI4-Lite 暫存器

**用途：** 暫存器表在 `docs/spec.md` §5.5（ID、CTRL、THRESH、WIDTH、HEIGHT、MAX_KP、KP_FIFO_LIMIT、ERR（W1C）、各種計數器、INFO、LAT）。

**關鍵程式碼：**
- `fbe_regs.sv:77-91`、`:150-158`：AW、W、AR 一律先放進 holding 暫存器，之後才讀寫暫存器表。AXI 輸入腳位到暫存器表之間沒有組合路徑。同一時間最多一筆未完成的寫和一筆未完成的讀。
- `fbe_regs.sv:93-102`：位元組 strobe 合併函式 `merge`。
- `fbe_regs.sv:110-111`：KP_FIFO_LIMIT 把**整個 32-bit 寫入值**夾在 1..DEPTH 之間。這是 bug #4：原本只夾 [10:0]，寫 0x800 會變成 limit 1；而且回歸測試的期望值也照抄了同樣的截斷，RTL 和測試「一起錯」。
- `fbe_regs.sv:112-116`、`:132`：`live_cfg_ok` 用「下一拍的 W/H」來算，寫入後下一拍就跟暫存器一致。
- `fbe_regs.sv:117`、`:176`：`r_err <= (r_err & ~err_clr) | err_set`，**同一拍的 set 優先於 clear**。
- `fbe_regs.sv:177-184`：`frame_done` 時鎖存各計數；DROP_TOTAL 是 32-bit 飽和（`:163-164`、`:183`）。
- `fbe_regs.sv:189-207`：**SOF 時 shadow**，設定在下一張影像開始時才生效。
- `fbe_regs.sv:216-236`：讀取多工器；INFO 包含 PATCH、MAX_W、BRIEF_EN，LAT 暫存器則回報 FAST/BRIEF 的 LAT（除錯用）。

**被問「為什麼 set 優先」：** 軟體讀到 ERR 後寫 1 清除，如果清除和新錯誤剛好同一拍發生，clear 優先的話新錯誤會無聲消失。bug #6：把優先順序反過來時，原本所有 gate 都還是 PASS，代表有 coverage 漏洞。後來加了 cocotb 測試 `test_err_set_beats_w1c`，掃描 clear 相對於錯誤事件的時間點，對這個 mutant 會 FAIL（`build/cocotb.log`：3 個測試、0 failure）。

**陷阱：** `fbe_regs` 的 toggle coverage 是 92.87%，因為 32-bit 計數器的高位元在測試裡不會翻轉（`coverage.json`）。

---

### 2.4 `rtl/fbe_fifo.sv`：通用 FWFT FIFO

**用途：** kp FIFO（30-bit × 1024）和輸出 FIFO（321-bit × 512，FAST-only 版是 64-bit）共用的模組。

**結構：**
- `fbe_fifo.sv:40-61`：simple dual-port RAM（1 個寫埠、1 個暫存器讀埠），寫和讀分在兩個 `always` 區塊，Yosys 才會推論成 ECP5 DP16KD。
- `fbe_fifo.sv:48-51`：`pop`、`buf_after`、`ram_re`。只有 prefetch buffer 在這一拍結束後不會滿的時候才讀 RAM。
- `fbe_fifo.sv:63-83`：指標、`ram_cnt`、`count`（邏輯佔用量 = 推入 − 取出）；`almost_full` **是暫存器輸出**（第 73 行），比 count 晚一拍。
- `fbe_fifo.sv:85-99`：2-entry prefetch buffer `b0/b1`，提供 FWFT 語意，而且每拍都能 pop。
- `fbe_fifo.sv:105-113`：模擬斷言（滿了還推入、空了還取出、prefetch 溢位）。

**時序：** 從寫入到 `rd_valid` 是 3 個時脈（第 16 行註解）。

**被問「為什麼 almost_full 用暫存器」：** 時序。代價是呼叫端要多留 margin：如果請求到寫入之間有 W 拍，`AF_MARGIN ≥ W+1`。頂層的輸出 FIFO 用 4。

**陷阱：** `count` 和 `rd_valid` 不同步：剛寫入的項目，count 已經加 1，但 3 拍後才看得到。准入邏輯用的是 count（符合 spec），pop 用的是 `rd_valid`。`fbe_fifo` 的 toggle 是 91.79%，因為 512/1024 深度的 count 高位元很少翻轉（`coverage.json`）。

---

### 2.5 `rtl/fbe_out.sv`：輸出序列化

**用途：** 把 FIFO 項目 {has_desc, word0, desc} 轉成 1 個 beat（沒有描述子／footer）或 5 個 beat（header + 4 個描述子 word）。

**關鍵程式碼：**
- `fbe_out.sv:24-28`：`beat` 計數；`is_foot = word0[63:61]==3'b111`（0xE/0xF）；`last`。
- `fbe_out.sv:31-35`：2-entry 輸出 skid（`q0/q1/qn`）；`s_take = ent_valid && !qn[1]`。**有空間才接，不看這拍有沒有 pop**，所以 `m_axis_tready` 不會組合式地影響 FIFO 讀取邏輯。
- `fbe_out.sv:37-47`：選 word 的多工器；`tlast = is_foot && last`。
- `fbe_out.sv:51-71`：循序邏輯。

**陷阱：** 系統 harness 會檢查「stall 期間 tdata/tlast 不能改變」（`tb/sys/harness.cpp:293`）。這條 AXI 規則常被忽略。

---

### 2.6 `rtl/fbe_linebuf.sv`：FAST 用的 line buffer

**用途：** 通用 SDP line buffer（`fbe_linebuf.sv:7-25`），寫和讀在同一個 `always`（`:22-25`），讀是暫存器輸出，有 read enable。

**重點：** 同位址 read-during-write 會讀到舊值；FAST 的資料路徑永遠不會發生這種情況，因為寫位址是目前 pin 的欄，讀位址是下一個 pin 的欄。

**被問「為什麼不用 true dual-port」：** 兩個寫埠的記憶體在 Yosys 的 ECP5 流程推論不出 block RAM，會被展開成 LUT（`docs/design-decisions.md` §7）。

---

### 2.7 `rtl/fbe_fast_nms.sv`：FAST-9/16 + 分數 + 3×3 NMS

**用途：** 串流 FAST 偵測器，功能等於 `model/fast_golden.fast_detect_with_score`。

**介面：** `clk, rst_n, clr, adv, pix, px, py, cfg_w, cfg_h, cfg_t, cfg_nms` → `kp_valid, kp_x, kp_y, kp_score`（`fbe_fast_nms.sv:26-44`）。

**管線（pin）：** 輸入 pin p 在 (px,py)：
- p+1：stage 0，7×7 視窗中心 = (px-3, py-3)
- p+6：分數管線 5 級的輸出，得到 smap(px-3, py-3)
- p+7：NMS 輸出，NMS 中心 = (px-4, py-4)
- ⇒ `LAT = 7`（`fbe_fast_nms.sv:45-46`），關鍵點 (xk,yk) 在 pin `yk*Wp + xk + 4*Wp + 4 + 7` 呈現。

**關鍵程式碼：**

| 行號 | 內容 | 重點 |
|---|---|---|
| `:67-69` | `wp_m1`（**暫存器**，`cfg_w + 15`）與 `px_nxt`（下一個欄位，在 Wp-1 時繞回 0） | **line buffer 提前一個 pin 讀**，RAM 輸出跟像素一起被 `rdq` 鎖存，視窗欄就是單純的暫存器，分數樹第一級前面沒有 RAM clock-to-out。`wp_m1` 改成暫存器是最後一輪時序修正，讓加法器不在 `px_nxt` 路徑上；cfg_w 在一張影像內是常數，所以晚一拍沒有影響。注意 PADX=16 寫死在 `+15` 裡。 |
| `:71-80` | stage 0：`vld0` 由座標決定（`px∈[6,W-1]`、`py∈[6,H-1]`） | 有效視窗的每個像素都是本張影像寫入的，殘留資料不影響結果。 |
| `:82-98` | 6 個 raw line buffer 串接：第 i 個的寫入資料是第 i-1 個的讀出 | 相當於「列移位暫存器」，6 個 DP16KD。 |
| `:104-111` | 7×7 視窗：`col0..col5` 移位，`col6 = {rdq, pix0}` | 只用到圓周上 16 點和中心。沒用到的位元在 `:226` 標成 unused，合成時會被修剪。 |
| `:115-133` | 圓周 16 點依 **OpenCV 順序** 對應到視窗位置 | 順序錯的話角點判斷可能不變，但分數會變。 |
| `:142-149` | `fbe_fast_score #(.PIPE(1))`；座標當 side band 一起走 | |
| `:154-158` | 分數 line buffer 的讀位址 `sraddr` = px0 延遲 S-2 拍 | 一樣是提前讀。 |
| `:167-180` | 2 個分數 line buffer：row-1 存 {corner, score}（9b），row-2 存 score（8b） | |
| `:183-190` | 3×3 NMS 視窗 A/B/C 三欄 | |
| `:193-195` | `nms_ok`：中心分數**嚴格大於** 8 個鄰居 | 非角點的分數是 0，所以「鄰居不是角點」等同於比 0 大。 |
| `:197` | `pos_ok`：NMS 中心必須在 `3..W-4 × 3..H-4` | 對應 OpenCV 只在 3..N-4 計算；第 N-3 列永遠是 0，所以 N-4 列的 NMS 看到的下方鄰居都是 0。 |
| `:203-209` | **warm-up 計數器** `arm_cnt`：clr/reset 後要經過 S+1 個 adv 才放行 | bug #1 的修正：abort 之後出現「幽靈關鍵點」，例如在一張 37×44、沒有角點的平坦影像上出現 (12,6) 分數 63。 |
| `:211-219` | 輸出暫存器：`kp_x = pxs-4` 等等 | |

**被問「為什麼」：**
- 為什麼分數樹要用 min/max，而不是直接算 9-bit 的 d？見 2.8。
- 為什麼 NMS 用 strict `>`？因為 OpenCV 是這樣做。改成 `>=` 時 FAST unit test 會 FAIL（mutation check，`docs/bug_log.md`）。

**驗證數字：** FAST unit test 跑 4 個 seed，共 5,440 個 frame-run、369,834 個關鍵點，0 mismatch、0 pin error、0 hold violation（`adv=0` 時輸出不能變），每個 seed 約 215 張影像被中止（`build/fast_unit/report.json`、`build/fast_unit.log`）。

**陷阱：** `clr` 優先於 `adv`。`kp_valid` 只在 `adv` 時更新，所以消費端必須用 `adv_q && kp_valid` 來判斷（頂層的 `det`，`fbe_top.sv:236`）。coverage 沒打到的 `fbe_fast_nms.sv:223` 是只在模擬時存在的「LAT inconsistent」`$display`。

---

### 2.8 `rtl/fbe_fast_score.sv` + `rtl/fbe_fast_score_comb.sv` + `rtl/fbe_fast_preg.sv`：分數樹

**定義（`fbe_fast_score.sv:1-32`）：** `d_k = v - p_k`，score = `max(t, max_arcs min(d), max_arcs min(-d)) - 1`，也就是「這個像素仍然是角點的最大門檻值」再減 1，不是 SAD。

**最佳化的寫法：**
- 一個弧上 `min(v - p) = v - max(p)`、`min(p - v) = min(p) - v`。所以只要算每個 9 點弧的 min/max（8-bit 無號數），**不需要每個像素一個減法器**。
- A = v − min_k(max_arc_k)（最好的暗弧），B = max_k(min_arc_k) − v（最好的亮弧），M = max(A,B)；角點 ⇔ M > t；分數 = M − 1。
- 弧的極值用滑動視窗分解：e2 → e4 → e8 → e9（環狀 mod 16）。

**5 級管線（`fbe_fast_score.sv:53-116`）：**
1. `fbe_fast_c1`（`fbe_fast_score_comb.sv:12-32`）：兩兩、四個一組
2. `fbe_fast_c2`（`:35-55`）：八個一組、9 點弧
3. `fbe_fast_c3`（`:59-83`）：16 → 2
4. `fbe_fast_c4`（`:87-98`）：2 → 1，加上 `A-1 = v + ~dmn`、`B-1 = bmx + ~v`（10-bit 二補數）
5. `fbe_fast_c5`（`:102-116`）：和 t 比較、取 max、分數多工器。**門檻值只在最後一級使用**。

`fbe_fast_preg.sv:18-34`：`PIPE=1` 時是帶 valid 的管線暫存器，`PIPE=0` 時就是導線。這樣 formal miter 可以直接拿組合邏輯核心來比。

**被問「為什麼拆成 comb 檔」：** 為了讓 formal 能分段證明（見 §3.4）。

**時序故事：**
1. 原本 `max(score, t)` 的進位鏈接到結果暫存器的同步 reset/enable，FAST 模組在 -6 只有 66.2 MHz。改成最後一級才套門檻、line buffer 提前讀之後，FAST 模組本身達到 91.3 MHz，並重新做了 formal 證明（bug #2）。
2. 後來發現這個 gate 量的是單獨的模組，輸入沒有被計時（bug #3）。改成真正的 `fbe_top`（BRIEF_EN=0）並重構頂層。

目前 FAST-only 真實頂層是 89.7 MHz @-6、110.7 MHz @-8（`synth.md`）。完整版 P25 的 -6 關鍵路徑現在落在分數樹第 2→3 級（`u_score.u_r2` → `u_c3`，`build/syn/full_p25/pnr_s6.log`），已經不在 BRIEF 上。

**coverage：** `fbe_fast_score.sv` 和 `fbe_fast_score_comb.sv` 的 toggle 都是 100%（`coverage.json`）。

---

### 2.9 `rtl/fbe_brief.sv`：BRIEF-256

**用途：** 串流 BRIEF-256 描述子，功能等於 `model/brief_golden.py`。

**介面（`fbe_brief.sv:30-43`）：** `clk, rst_n, clr, adv, pix, px, py, cfg_w` → `desc[255:0]`（暫存器輸出，在 `adv` 時更新）。`cfg_w` 是新增的埠（spec §4），只用來算 line buffer 的提前讀位址。

**結構（依資料流）：**

| 行號 | 內容 | 重點 |
|---|---|---|
| `:45` | `localparam LAT = 5` | 和 `fbe_top.sv:70` 的 `BRIEF_LAT` 一致。 |
| `:50-52` | include 兩張配對表，依 PATCH 選一張 | |
| `:73-75` | `wp_m1 <= cfg_w + 15`（暫存器）、`px_nxt` | line buffer 提前一欄讀，和 FAST 相同的技巧。見下方 bug #11。 |
| `:80-83` | raw line buffer（4 列放在同一顆 RAM，`fbe_brief_linebuf`），輸出 5 像素直行，**全部是正反器** | |
| `:91` | 垂直 1-4-6-4-1：`r0 + r4 + ((r1+r3)<<2) + (r2<<2) + (r2<<1)` | 只用移位加法，不用乘法器，最大值 4080。 |
| `:93-102` | 5 級直行和移位暫存器 `cs0..cs4` | |
| `:110-116` | 水平 1-4-6-4-1 + 128，取 `[15:8]` → `s_reg` | 就是 `(Σ k_i k_j I + 128) >> 8`，可分離實作，整數 bit-exact。 |
| `:121-124` | 平滑後的 line buffer（PATCH-1 列放在同一顆 RAM） | |
| `:130-145` | PATCH×PATCH 視窗移位暫存器 | 只有配對表實際用到的像素，以及它們前面的移位鏈會被合成保留：P25 是 277/625，P31 是 343/961（`docs/design-decisions.md` §5）。 |
| `:150-166` | 256 個比較器：(dx,dy) 在 elaboration 時換成視窗索引（localparam），bit k = `s(c+(dx1,dy1)) < s(c+(dx2,dy2))` | |

**時序合約（`fbe_brief.sv:17-25`、`docs/spec.md` §4）：** pin p 呈現的 desc 是中心在 `c = p - (R+2)*(Wp+1) - LAT` 的描述子。`R+2` = patch 半徑 + 平滑半徑。原始直行 p+1、直行和 p+2、`s_reg` p+3、視窗中心再加 2 個 pin 到 desc，所以 LAT = 5。提前讀加上重新打一拍，**不增加 LAT**。

**沒有 valid 旗標、`clr` 沒用到：** 有效性完全由幾何決定。中心不在 `R+2..W-3-R` 時，desc 本來就是 don't-care，頂層用 `h_dv` 把它遮掉。

**bug #11：** 為了修完整版的時序（bug #10：raw RAM clock-to-out 5.8 ns 直接進入平滑加法樹，原本只有 67.2 MHz），BRIEF 的 line buffer 改成提前讀。第一版因為 `fbe_brief` 沒有 `cfg_w`，就「從 raster 學 Wp」（`px==0` 時，前一個 pin 的 px 就是 Wp-1）。問題是：每張影像第一列學到的值是上一張影像的，reset 後、abort 後或 W 改變時，列 0 → 列 1 交界那次讀取錯了，覆蓋掉原始像素 (0,0)，導致平滑像素 s(2,2) 錯誤（reset 後是 X，W 改變後是 195 對 196）。
- **為什麼所有描述子測試都 PASS？** 因為兩張配對表都沒有用到「中心 (R+2,R+2) 偏移 (−R,−R)」的那個點，所以錯的 s(2,2) 從來沒有進到任何描述子裡。
- **誰抓到的？** 第二次 adversarial review 用 Icarus testbench 直接觀察平滑後的中間串流。
- **修法：** 加 `cfg_w` 埠，暫存 `cfg_w+15`，從每張影像的第一個 pin 就準確。
- **教訓：** 端對端的 bit-exact 比對可能藏住中間串流的錯誤，只要目前的設定剛好沒用到那個值。

**被問「為什麼不跟 FAST 共用 raw line buffer」：** 可以省大約 4 個 EBR，但會讓兩個模組的驗證邊界糾纏在一起。我選擇保持獨立（`docs/design-decisions.md` §9）。

**驗證數字：** brief unit test 在 0%、30%、70% 的 adv gap 下比對：P25 有 67,719 個描述子，P31 有 60,273 個，共 127,992 個，0 mismatch（`build/brief_unit.log`）。mutation：把 LAT 改成 4 會產生 55,701 個描述子 mismatch（`docs/bug_log.md`）。coverage 沒打到的 `fbe_brief.sv:56` 是只在模擬時存在的 PATCH 檢查 `$display`。

**陷阱：** brief unit harness 從 RTL 讀 LAT（`tb/brief_unit/tb_brief_top.sv` 把 `u_dut.LAT` 接到埠上），所以改 LAT 不需要改測試；但 `fbe_top.sv:70` 的 `BRIEF_LAT` 一定要一起改。

---

### 2.10 `rtl/fbe_brief_linebuf.sv`：BRIEF 用的多列延遲

**用途：** N 列 × DW 位元，打包成一顆寬度為 N*DW 的 SDP RAM。用 padded 欄位定址，所以延遲剛好是一個 padded 列（Wp 個 pin），不管影像多寬。

**關鍵程式碼：**
- `fbe_brief_linebuf.sv:23-29`：介面，`addr`（目前 pin 的欄，寫入用）和 `raddr`（下一個 pin 的欄，提前讀）。
- `:30-31`：`(* no_rw_check *)` 的 RAM。
- `:38-45`：寫入資料 = `{rq[(N-1)*DW-1:0], din_q}`，也就是讀出的前 N-1 列往下移一列，加上新像素。一顆 RAM 就做到 N 列移位。
- `:48-50`：寫埠用上一個 pin 的位址／資料（打過一拍），同一拍的讀寫位址不會撞在一起。
- `:53-55`：讀埠，提前一欄。
- `:57-63`：`rq <= rd` 重新打一拍，輸出 `dout = {rq, din_q}`（`:65`）全部是正反器，消費端路徑上沒有 RAM clock-to-out，而且不增加延遲。

**陷阱：** N*DW 很寬（P25 的平滑 line buffer 是 24×8 = 192 bits），EBR 數量由寬度決定。`raddr` 必須是準確的下一欄，算錯就是 bug #11。

---

### 2.11 `rtl/brief_pairs_25.svh` / `brief_pairs_31.svh`：配對表

- 由 `model/brief_golden.py: write_pairs_svh` 自動產生（「Do not edit」），seed `20261204 + PATCH`。
- 256 組 (dx1,dy1,dx2,dy2)，取樣自等向高斯分布（σ = PATCH/5），四捨五入後夾在 ±R，p=q 時重抽。
- 每組 24 bits = 4 × 6-bit 二補數，第 k 組在 `[24k +: 24]`。
- **RTL 和 golden 用同一張表**，所以不會出現兩邊樣式不一致的問題。`model/selftest_golden.py` 另外用一個逐點 scalar 版本檢查了 342 個描述子（`golden_selftest.json`）。
- bug #11 的隱藏原因就在這張表：沒有任何配對用到視窗最角落的 (−R,−R)。

---

### 2.12 `rtl/fbe_match.sv` + `fbe_match_popcnt.sv` + `fbe_match_ram.sv`：硬體 Hamming 2-NN 比對器（延伸項目）

**用途：** 吃 `fbe_top` 的 DESC_EN=1 輸出串流。每個 desc-valid 的關鍵點既是本張影像的 query，也是下一張影像的 reference（最多 512 個）。每個 query 輸出一筆記錄：best/second 距離、索引、ratio test（`5*best < 4*second`，也就是 Lowe 0.8 的整數形式，不需要除法器）。

**關鍵程式碼：**
- `fbe_match.sv:106-118`：`t2_merge`，合併兩個 top-2，**索引小的優先**（tie-break）。
- `fbe_match.sv:121-147`、`:270-305`：輸入解析（header + 4 個 word），格式錯誤時設 fmt_err、footer tag 改成 0xE。
- `fbe_match.sv:150-180`：issue 階段，每拍比 LANES=8 個 reference，`iss_mask` 遮掉超過 n_ref 的 lane。
- `fbe_match.sv:183-207`：8 條 lane，每條一顆 `fbe_match_ram`（SDP，乒乓兩個 bank）和一個 `fbe_match_popcnt`（4 級：nibble 查表 → 16 → 4 → 1，`fbe_match_popcnt.sv:37-48`）。
- `fbe_match.sv:215-242`：top-2 樹（heap 排列）和跨群組的累加。
- `fbe_match.sv:254-267`、`:336`：輸出 FIFO 與**單一暫存器的信用計數 `free`**。bug #9：原本是組合邏輯加總，只有 71.9 MHz，改成這樣後達到 84.9 MHz。
- `fbe_match.sv:361-381`：模擬斷言（信用帳、FIFO 溢位、g_last 過期等等）。

**數字：**
- 正確性：340 張影像、38,368 個 query，和 knn golden 0 不一致；和 cv2 knnMatch 比了 34,703 個 query，距離 0 不一致，其中 9,053 個 best 有平手，平手時的索引差異 0（`match_unit.json`）。
- 合成：LUT4 8,640、FF 4,062、DP16KD 64，84.9 MHz @-6、117.7 MHz @-8（`match_synth.json`）。
- 吞吐量：n_ref ≤ 40 時每個 query 5 clk，n_ref = 512 時 64 clk。
- mutation：tie-break 從 `<` 改成 `<=` 會產生 186 個 mismatch。

**陷阱：** 它不在 `fbe_top` 階層內，所以 coverage 報告裡沒有它的 coverage 點。

---

## 3. 驗證架構（由下往上）與執行方式

設計理念：**每一層都有「獨立的 oracle」**，避免 golden 和 RTL 犯同樣的錯（相關性 bug）。

### 3.1 Golden 對外部 oracle（`make golden`）
| 檢查 | 指令 | 結果 |
|---|---|---|
| FAST golden vs `cv2.FastFeatureDetector`（IPP 開／關，t ∈ {0,1,5,10,20,40,80,254,255}，含 1280×1024） | `python3 model/check_fast_vs_cv2.py --frames 200` | 7,208 組、7,896,104 個關鍵點、0 組不一致（`golden_vs_cv2.json`） |
| 平滑 vs `cv2.filter2D`；BRIEF vs scalar 重寫版；`admit()` vs 逐 pin cycle 模擬；Hamming vs cv2 | `python3 model/selftest_golden.py` | 平滑 OK；scalar 342 個；admit 750 個 case；Hamming OK（`golden_selftest.json`） |
| kNN golden vs cv2 knnMatch | `python3 scripts/knn_golden.py` | 8,380 個 query、0 個距離不一致、平手時索引差異 0（`knn_golden.json`） |

### 3.2 模組單元測試（`make unit`，Verilator）
| 測試 | 指令 | 結果 |
|---|---|---|
| FAST/NMS（隨機 adv gap、clr 位置、abort、`--x-initial unique` 隨機初始狀態；檢查 pin 時序與 hold） | `python3 tb/fast_unit/run.py` | 369,834 個關鍵點、0 mismatch／pin error／hold violation |
| BRIEF（P25/P31，gap 0/30/70%，每個有效中心都比對） | `python3 tb/brief_unit/run.py` | 127,992 個描述子、0 mismatch |
| Matcher（random／ties／protocol／real camera） | `python3 tb/match_unit/run.py` | 340 張影像、38,368 個 query、0 mismatch |

### 3.3 系統 gate（`make system` = `python3 tb/sys/regress.py [gate...] [--quick] [--jobs N]`）
| gate | 內容 | 結果 |
|---|---|---|
| parity | 18 種設定（9 個 t × NMS 開／關）× 200 張，RTL 直接和 cv2 比；另外 720 次 DESC_EN=1 重跑和 golden 逐 beat 比 | 3,600 張比 cv2 + 720 次比 golden，共 3,641,478 個關鍵點，0 不一致 |
| descriptors | 每個描述子 word == golden；cv2.BFMatcher 距離 == golden 距離 | 17,301 個描述子、6,111 個 match |
| drops | MAX_KP／LIMIT（小 limit + 1024 自然溢位） | 71 張中 51 張有丟棄、93,620 個丟棄（自然溢位 44,785 個） |
| stalls | 隨機 TVALID/TREADY | 280 張 |
| errors | 7 種協定錯誤注入 + 重新同步 | 756 張、252 張重新同步影像 |
| reset | 列中、最後一個 beat、DRAIN 時 reset | 270 張 |
| tiny | 7..16 × 7..16 全部尺寸、1280×1024、PATCH=31、BRIEF_EN=0 | 285 張 |
| coverage | Verilator line+branch／toggle | 99.18%（483/487）／97.77%（13,489/13,797） |

cocotb（`make cocotb`，Icarus）：暫存器、ingress 錯誤、ERR set vs W1C 同拍，3 個測試、0 failure（`build/cocotb.log`）。

### 3.4 Formal（`make formal` = `formal/run_formal.sh`，SymbiYosys）
- **證明的內容：** 最佳化後的分數樹（`fbe_fast_c1..c5` + 管線），對**所有** 16 個圓周像素 + v + t 的輸入，都和 naive 參考（`formal/fast_score_naive.sv`，16 弧 × 9 像素）等價。
- **為什麼要拆開：** 單一 miter 有 144 個自由輸入位元，solver 必須在 16×9 個減法中重新發現 `v−a < v−b ⇔ a > b`。`abc pdr`、`&cec`、z3 都超過 20 分鐘沒有結果（`formal/score_miter.sv` 開頭的註解、`docs/design-decisions.md` §6）。
- **拆成 8 個 lemma（`formal/score_miter.sby`）：**
  - `arc0/arc1`：對 naive 弧步驟做歸納；
  - `win`：c2∘c1 == 逐弧極值，116 s；
  - `cmb0/cmb1`：合併步驟歸納；
  - `tail`：c5∘c4∘c3，171 s；
  - `hold`：en=0 時輸出不變，用 abc pdr 做無界證明；
  - `seq`：PIPE=1 == PIPE=0 延遲 5 拍，用 BMC 跑到深度 10，**是有界的**。

  全部 PASS（`build/formal/*.log`）。
- **要誠實說明的地方：** 每個 lemma 都是工具證明的，但「8 個 lemma 串起來等於整體等價」這一步是**我手動推論的，沒有用工具檢查**（推論寫在 `formal/score_miter.sv` 開頭）。管線等價是有界 BMC 加上 hold 證明。
- **sensitivity：** 6 個植入的 bug（每種 task 一個）都被抓到（`docs/bug_log.md`）。

### 3.5 合成（`make synth` = `syn/synth_ecp5.sh`）
LFE5U-85F CABGA381，目標 75 MHz，單一 nextpnr seed。FAST-only 版本是 **gate**（不加 `--timing-allow-fail`）。目前三個版本在 -6 都過 75 MHz（`synth.md`）：

| 版本 | LUT4 | FF | DP16KD | Fmax -6 | Fmax -8 |
|---|---:|---:|---:|---:|---:|
| FAST-only（`fbe_top` BRIEF_EN=0） | 2,701 | 2,285 | 10 | 89.7 MHz | 110.7 MHz |
| 完整版 P25 | 5,508 | 8,670 | 39 | 84.0 MHz | 110.5 MHz |
| 完整版 P31 | 5,780 | 11,006 | 43 | 86.7 MHz | 111.8 MHz |

三個版本都沒有用到 DSP（MULT18X18D = 0）。

### 3.6 品質評估（`make quality`，`scripts/quality.py`）
10 張影像 × 8 種合成 homography，和 cv2 ORB 比較（`quality.md`）。

全部一起跑：`make all`（約 25-35 分鐘，P&R 佔大部分時間）。`scripts/summary.py` 若發現報告比原始碼舊會 FAIL，這是 bug #8 的修正；目前 `summary.md` 顯示「all fresh」。

---

## 4. 5 分鐘白板講解順序

1. **(0:00–0:40) 問題與合約。** 畫最上面的方塊圖。「AXI-Stream 灰階進來，關鍵點 + 256-bit 描述子出去。合約是：FAST 部分和 OpenCV 5.1.0 bit-exact。」直接報數字：3,600 張影像直接和 cv2 比，0 mismatch。
2. **(0:40–1:40) pin 域。** 畫 padded raster（W+16 × H+1）和 `adv`。「每一級只在 adv 時前進，所以狀態是 pin 索引的純函數，stall 不影響結果。」
3. **(1:40–2:40) FAST 管線。** 6 個 line buffer → 7×7 視窗 → 5 級分數樹（min/max 分解、門檻放最後）→ 2 個分數 line buffer + 3×3 NMS → LAT 7。順帶講分數定義和 strict `>`。
4. **(2:40–3:40) BRIEF 與 FIFO 銜接。** 畫下面的時序圖：push 在 `lin+4Wp+4+L`，pop 在 `lin+(R+2)(Wp+1)+L`。為什麼是丟棄而不是 stall（deadlock），為什麼丟棄是決定性的（golden `admit()` 可以重現）。
5. **(3:40–4:20) 流量控制與錯誤。** 輸出 back-pressure 會停住輸入（不會掉資料）；協定錯誤時 abort、送 0xE footer、重新同步。
6. **(4:20–5:00) 驗證與時序。** 金字塔：golden vs cv2 → unit → system gates → formal → coverage → synth。時序：FAST 分數樹 66 → 91 MHz；review 發現 gate 量錯模組；重構頂層；BRIEF line buffer 提前讀並打一拍；完整版 P25 84.0 MHz 過 75 MHz。最後補一句 bug #11（中間串流錯誤被端對端測試藏住），以及限制：不具旋轉不變性（rot30 時 precision 只有 0.05）。

---

## 5. ASCII 時序圖（pin 域）

以關鍵點 (x, y) 為例，`lin = y*Wp + x`，`Wp = W + 16`，`R = (PATCH-1)/2`，`L = max(FAST_LAT=7, BRIEF_LAT=5) = 7`。

```
pin（相對 lin）                 事件
─────────────────────────────────────────────────────────────────────────────────────────
lin                           像素 (x,y) 進入（adv_q=1, px_q=x, py_q=y）
lin + 3*Wp + 3                像素 (x+3,y+3) 進入 → 以 (x,y) 為中心的 7×7 視窗湊齊
lin + 3*Wp + 4                stage 0 視窗暫存器（中心 = (x,y)），vld0 由座標決定
lin + 3*Wp + 9                5 級分數樹輸出 smap(x,y) = {corner, score}
lin + 4*Wp + 4                像素 (x+4,y+4) 進入 → (x,y) 的 3×3 NMS 所需的分數都已產生
lin + 4*Wp + 4 + 7            kp_valid(x,y) 呈現（FAST LAT=7）→ 准入判斷 → PUSH（DK=0）
        │                     （count 下一拍才更新；同一拍的 pop 不釋放空間）
        │   在 kp FIFO 裡停留 (R-2)*(Wp+1) 個 pin
        │   P25：10*(Wp+1)，W=640 時 = 6,570 pin；P31：13*(Wp+1) = 8,541 pin
        ▼
lin + (R+2)*(Wp+1) + 5        fbe_brief 輸出中心 (x,y) 的 desc（BRIEF LAT=5）
lin + (R+2)*(Wp+1) + 7        經過 DB=2 級延遲；中心追蹤器 (cx,cy)==(x,y)
                              → POP + 擷取 desc（desc_valid 由座標決定）→ 寫入輸出 FIFO
  +3 個時脈（不是 pin）        輸出 FIFO 頭 valid（FWFT）→ fbe_out 送出 5 個 beat
                              （header, w0, w1, w2, w3），m_axis_tready 可以任意停頓
```

數值範例（W=640 → Wp=656，P25 → R=12）：PUSH 在 `lin + 2,635`，POP 在 `lin + 14*657 + 7 = lin + 9,205`。

示意（橫軸 = pin）：

```
pin →   lin          lin+3Wp+3      lin+4Wp+4  +7                     lin+(R+2)(Wp+1)+L
         │               │              │       │                              │
輸入     ●(x,y) ········ ●(x+3,y+3) ··· ●(x+4,y+4)
FAST                     [7×7]→[score×5]→[NMS 3×3]→ kp
FIFO                                            PUSH ════════ kp FIFO ════════ POP
BRIEF    ●··· 5×5 平滑 ··· PATCH×PATCH 視窗 ··························· desc(x,y) ─DB─┘
OUT                                                                            └→ 輸出 FIFO → 5 beats
```

時脈與 pin 的關係（有 stall 時）：

```
clk     : 1  2  3  4  5  6  7  8
adv_q   : 1  1  0  0  1  0  1  1        ← adv_q=0 的時脈，所有資料路徑暫存器保持不變
pin     : p  p+1 -  -  p+2 -  p+3 p+4   ← 結果只跟 pin 有關（fast unit 的「hold」檢查：0 violation）
```

影像結束：最後一個 padded pin 之後進入 DRAIN。中心走不到的 FIFO 項目（都是 desc-invalid，因為 `y > H-3-R`）會依序以零描述子 pop 出來，最後送出 footer（tag 0xF）。

---

## 6. 常見問題

- **pin ≠ 時脈。** 講 LAT 時一定要說「pins」。raster 暫存器多出的 1 拍不改變 pin 延遲。
- **parity 的說法要精確：** 3,600 張影像直接和 cv2 比；另外 720 次 DESC_EN=1 重跑是和 golden 逐 beat 比。不要說 4,320 張都和 cv2 比過。
- **NMS 關閉時 cv2 回報的 response 是 0**，但 RTL 仍然輸出真正的分數（STATUS.md 的待決事項）。parity gate 在 NMS 關閉時，(x,y) 和 cv2 比，分數和 golden 比。
- **cv2.BFMatcher 檢查抓不到位元排列錯誤**（Hamming 距離在一致的位元排列下不變），所以描述子排列是用 RTL word == golden word 直接比對（bug #5）。
- **端對端 bit-exact 不等於中間串流正確**（bug #11）。被問「你怎麼知道沒有藏起來的 bug」時，這是最好的誠實答案。
- **測試和 RTL 一起錯：** KP_FIFO_LIMIT 截斷（bug #4）。現在期望值從 spec 推導，不從 RTL 抄。
- **假 PASS：** 時序 gate 曾經在錯的模組上 PASS（bug #3）；mutation 執行曾經覆蓋報告（bug #8）。
- **formal 的範圍：** lemma 之間的串接是手動推論，管線部分是有界 BMC；不要說成「整個設計都 formal 證明過」。
- **Fmax 是單一 seed 的 nextpnr 估計**，沒有做多 seed 掃描。
- **沒有上板實測**：所有數字都來自模擬和 P&R 報告。

---

## 7. v2 導覽：`fbe_top_v2` 的資料路徑，逐層走一遍

規格：`docs/spec_v2.md`；設計取捨：`docs/design-decisions.md` §10–12。v1 的檔案一個都沒改，v2 是新的頂層模組 `rtl/fbe_top_v2.sv`，對外介面與 v1 相同，多一個參數 `NLEV`（2 或 3，預設 3）。行號以目前的 RTL 為準。

```
s_axis ─► fbe_ingress (v1) ─► 2 筆 raster skid ─► 第 0 層 pin bus ─┬─► fbe_v2_level[0]（fbe_fast_nms + fbe_orb_desc，寬 MAX_W）──┐
                                                                    └─► fbe_pyrdown[0] ─► fbe_lvl_raster[1]（1024 筆 FIFO）           │
                                                                          ─► 第 1 層 pin bus ─┬─► fbe_v2_level[1]（寬 MAX_W/2）────────┤
                                                                                              └─► fbe_pyrdown[1] ─► fbe_lvl_raster[2]  │
                                                                                                    ─► 第 2 層 pin bus ─► fbe_v2_level[2]（寬 MAX_W/4）─┤
                                       m_axis ◄─ fbe_v2_out ◄─ 輸出 FIFO（512 × 322 bit）◄─ round-robin 仲裁器 ◄─ 每層一個 292-bit holding 暫存器 ◄─┘
```

### 7.1 第 0 層：ingress、skid 與 `go0_r`
- `fbe_ingress` 是 v1 原封不動的模組：檢查 AXI 協定、產生 (W+16)×(H+1) 的 padded raster。它唯一看到的 stall 是「skid 滿了」（`sk_cnt[1]`），所以沒有組合邏輯路徑回到 ingress。
- 第 0 層的 pin bus 是 2 筆 skid 的頭。為了時序，skid 頭複製了三份（`fbe_v2_skidhead`，keep_hierarchy），分別給 FAST、orb 和金字塔。
- **推進訊號**：`adv0 = go0_r & adv_ok0`，兩個都是暫存器。`go0_r`（`fbe_top_v2.sv:205-206`）是「下一個時脈 skid 裡有 pin」且第 1 層 raster 不 almost-full 且輸出 FIFO 不 almost-full。後兩者因此晚一個時脈才被看到，這是安全的：
  - raster FIFO 的 AF margin 是 4，可容忍最多 3 個時脈的生產者延遲。證明在 `fbe_lvl_raster.sv` 開頭；以 `fbe_pyrdown` 為生產者時，最多可容忍 8 個時脈。
  - 輸出 FIFO 的寫入由仲裁器負責，仲裁器每次 grant 前都在同一個時脈檢查 `out_af`（`fbe_top_v2.sv:383`）。
- 第 0 層 bus 的 `clr` 是 ingress `clr0` 延遲一拍（`clr0q`）。那一拍 `go0_r` 是 0，所以 `adv0` 和 bus `clr` 不會同時出現。

### 7.2 每一層的後端：`fbe_v2_level` = `fbe_fast_nms` + `fbe_orb_desc`
- `fbe_fast_nms` 就是 v1 的 FAST-9/16 + NMS（LAT 7），只是寬度改成 `MAX_W >> l`（`fbe_v2_level.sv:65`）。
- `fbe_orb_desc`（`fbe_v2_level.sv:73`）分四個階段：
  1. **准入**：規則和 v1 spec 5.2 一樣（先 MAX_KP，再看 FIFO limit；`fbe_orb_desc.sv:159`），用 PATCH 31 的時序。push 在 `lin + 4*Wp + 4 + 7`，擷取／pop 在 `lin + 17*(Wp+1) + 7`。所以 golden 直接用 `admit(patch=31)` 套在該層尺寸上。
  2. **讀 patch**：在描述子有效的關鍵點（17 ≤ x ≤ W−18、17 ≤ y ≤ H−18）的擷取 pin，用 `stall_req` 讓該層停 36 個時脈：從 35 列的 line buffer（`fbe_orb_lb`，一個 280-bit 寬的 RAM）讀 35 欄，再把串流的提前讀位址讀回來。RAM 內容在 adv=0 時不變，所以 stall 不影響結果。
  3. **背景計算**（串流同時繼續）：
     - `fbe_orb_colproc` 在未平滑影像、半徑 15 的 ORB 圓盤上算 m10/m01。m10 = 15·T − Z，不用乘法器。同時產生 5×5 二項式平滑後的 31×31 patch。
     - `fbe_orb_bin` 用半開象限和 Q16 tan 常數算出 32 bin，不用 atan，延遲 8 個時脈。
     - `fbe_orb_steer` 依 bin 從排程 ROM（`rtl/orb_steer_rom.svh`，由 golden 表產生）把需要的 patch 像素載入 slot 暫存器，256 個比較器是固定接線。bin 16–31 由 0–15 做 180° 鏡射。
  4. **輸出**：紀錄 {x, y, score, dv, bin, desc} 進 2 筆的輸出 buffer。描述子無效的關鍵點，在 pop 那一拍就寫出 bin 0、desc 0 的紀錄。
- **`adv_ok`**（`fbe_orb_desc.sv:372`）：提前一拍從下一狀態算出的保守版 `!stall_req`，是暫存器。模擬中 assert `adv_ok => !stall_req`。
- **吞吐量**：每個有效關鍵點引擎約忙 114 個時脈。36 個 stall 時脈是下限；下一個 pop 在引擎忙碌時到來，就會再停，單元測試平均 101.9（`orb_unit.json`）。

### 7.3 從第 l 層到第 l+1 層：`fbe_pyrdown` → `fbe_lvl_raster`
- `fbe_pyrdown`（`fbe_top_v2.sv:289`）吃第 l 層的 pin bus，只在第 l 層的 adv 上更新：
  - S1 是 4 條原始 line buffer；
  - S2/S3 做垂直方向的反射選擇與 `V = VA + 4VB + 6VC`；
  - S4/S5 做水平方向的反射選擇，最後 `(HA + 4HB + 6HC + 128) >> 8`。
  
  輸出在偶數欄、偶數列產生；最後一列在唯一的虛擬列中產生，最後一欄落在 16 個虛擬欄內。反射只是「選哪個取樣點」，由 pin 座標決定（上 y=2、左 x=2、下 y=H、右 x=W 或 W+1）。
- `fbe_lvl_raster`（`fbe_top_v2.sv:275`）把第 l+1 層的像素存進 FIFO（`RAST_DEPTH = 1024`，一個 DP16KD），再重建第 l+1 層的 padded raster：虛擬像素不等資料，真實像素要等 FIFO 頭有效。
  - `go_l` 是提前一拍算出的暫存器，後面有 1 筆 head 暫存器。
  - `stall_up`（almost-full）讓上一層停下；`stall_dn_l = !adv_ok_l | stall_up_{l+1}`；自己的 `stall_up` 絕不回授到自己的 `stall_dn`（避免 deadlock）。
  - 每一層的 `adv_l = go_l & adv_ok_l`，由 `fbe_v2_advbuf` 為每個使用者各複製一份，避免一顆 LUT 驅動整層的高扇出致能。

### 7.4 第 2 層與 NLEV
第 2 層和第 1 層的結構完全相同，寬度是 `MAX_W >> 2`；它下面沒有金字塔，`stall_up_NLEV = 0`。NLEV=2 時第 2 層整個不存在。小於 7 的層不會產生關鍵點；tiny gate 測了 7..20 全部正方形尺寸（第 2 層小到 2×2）。

### 7.5 合併輸出與 footer
- 每層前面有一個 292-bit holding 暫存器，讓 `rec_ready = !hold_valid` 是暫存器。round-robin 仲裁器用常數 part-select 的 AND-OR mux（不是變數 part-select，見 bug #14），寫入 512 × 322-bit 的輸出 FIFO（`fbe_top_v2.sv:517`）。`fbe_v2_out` 每筆送 1 或 5 個 beat。
- **Footer**：在 ingress 的 `footer_push` 那一拍（`fbe_top_v2.sv:490`）把每層的計數鎖存下來，之後依層序寫出，最後一個帶 TLAST 和 `irq_frame_done`（bug #16）。格式：`[63:60]` F（中止為 E）、`[59:58]` level、`[57:40]` drop_fifo（18 bit 飽和）、`[39:20]` drop_maxkp、`[19:0]` emitted。
- **中止**：clr 一拍一層往下傳；`footer_room` 等 clr 傳到最後一層、所有 orb 輸出 buffer 都空了才放行 footer。所以中止畫面每層的內容都是 golden 紀錄的前綴。

### 7.6 v2 驗證與數字（全部 0 mismatch）
| 層級 | 內容 | 結果 |
|---|---|---|
| golden vs cv2 | `pyr_down` vs `cv2.pyrDown`；golden 金字塔上的 FAST vs cv2 FAST 跑在 `cv2.pyrDown` 上；整數 bin vs atan2／cv2.ORB | 668 組；966 組、557,025 個關鍵點；299,998 / 300,000 與 floor(atan2) 相同，vs cv2.ORB 99.97 % 同 bin、100 % ±1（`golden_v2.json`） |
| `tb/pyr_unit --negative` | 金字塔 RTL vs golden | 834 次畫面執行 = 417 張 × 2 種 build；1,116,714 + 281,273 個像素；負向 build 會觸發溢位 assertion |
| `tb/orb_unit` | 方向 + steered BRIEF vs golden | 195 張、199,597 筆紀錄、159,165 個有效描述子 |
| `tb/sys_v2/regress_v2.py` | parity · rotation · drops · stalls · errors · tiny · coverage | 310 / 144 / 71 / 192 / 624 / 412 張；coverage 97.39 %。drops gate 另含一張 1280×1024 的 18-bit `drop_fifo` 飽和畫面 |
| `syn/synth_v2.sh` | ECP5-85F，seed 1（NLEV=3 -6 用 seed 3），不加 `--timing-allow-fail` | NLEV=2：-6 為 80.15 MHz、-8 為 95.65 MHz；NLEV=3：-8 為 96.10 MHz，-6 為 **75.51 MHz PASS**（nextpnr seed 3；seed 1/2/4 為 74.96/74.92/74.65 MHz，未過，餘裕幾乎為零） |

### 7.7 v2 容易被追問的地方
- **不要說「bit-exact atan2」。** 是與 floor(atan2) 在 299,998 / 300,000 組上一致的整數規則。
- **吞吐量不是每個時脈一個 pin。** 每個有效關鍵點約 114 個引擎時脈；640×480 上每個第 0 層 pin 要 1.00 / 2.65 / 11.55 個時脈（最小／中位數／最大）。36 是下限，不是典型值。
- **pyr_unit 的 834 張**是 417 張 × 2 種 build，不是 834 張不同畫面。
- **評估的弱點**：octave 之間的尺度（0.63×、1.59×）明顯輸 ORB 8×1.2；ORB 8×1.2 的正確配對約是 2 倍；沒有旋轉時 steering 反而扣分（0.79× 時 precision 0.781 vs v1 0.910）。
- **穩健設定**：NLEV=2 用 -6、NLEV=3 用 -8（NLEV=3 在 -6 只在 seed 3 通過，餘裕幾乎為零）。
