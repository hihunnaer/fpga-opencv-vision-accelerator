# jpeg-exact 程式碼導覽（繁體中文）

本文依資料流順序逐一介紹 RTL 模組，接著是 golden model、Verilator harness、回歸與 fuzz 腳本、形式驗證。
程式碼引用都標明 `檔案:行號`，以目前的檔案為準。數字都來自 `reports/` 下的檔案。設計取捨見 `docs/design-decisions.md`，bug 歷史見 `docs/bug_log.md`（B1–B18）。

資料流（`rtl/jpeg_enc_top.sv`）：

```
s_axis 像素 ─▶ frame_guard ─▶ skid ─▶ rgb2ycc ─▶ skid ─▶ strip_reader ─▶ dct2d ─▶ skid ─▶ quantizer ─▶ skid
            ─▶ symbol_gen ─▶ huff_enc ─▶ code FIFO 512x33 ─▶ skid ─▶ bit_packer ─▶ byte_stuffer
            ─▶ 位元組 FIFO 2048x9 ─▶ out_mux（標頭預取 + scan + EOI）─▶ m_axis 位元組
axil_regs：設定、量化表寫入、STATUS/計數器；頂層：soft reset 延後套用、量化表 FF
```

全設計共通的規則（`docs/coding-rules.md`）：

1. 單一時脈、同步高態有效重置。
2. 每個級間邊界都是 valid/ready，`ready` 要嘛是正反器，要嘛最多一層邏輯。
3. 長的 ready 鏈用 `skid_buf` 切斷。

---

## 1. frame_guard：影格邊界、錯誤、設定檢查

**職責：** 用 x/y 計數器對照 SOF 時鎖存的 WIDTH/HEIGHT，偵測五種錯誤。出錯時用合成的零樣本把影格補完。

```systemverilog
assign last_x    = (x == w_m1);                          // rtl/frame_guard.sv:40  w_m1 在 SOF 時暫存
assign e_mid   = s_tuser && !at_origin;                  // :46
assign e_early = !e_mid && s_tlast && !last_x;           // :47
assign e_late  = !e_mid && !s_tlast && last_x;           // :48
```

**握手（`:51-69`）：**

- `S_IDLE`：`s_tready = !s_tuser || (start_ok && !cfg_ok)`。沒帶 SOF 的雜散像素直接收下丟掉（missing SOF，
  每一串只算一次錯，`:107-109`）。合法的 SOF 會被擋住，等到 `start_ok`。設定不合法的 SOF 則被收下丟掉，
  整張影格都會被拒絕。
- `S_ACTIVE`：`s_tready = any_err ? !e_mid : px_ready`（`:59`）。
  - 一般錯誤：出錯的像素被收下丟掉。
  - **影格中出現 SOF：不消耗（TREADY=0）**，等填補結束後由它開始下一張影格。
  - `px_valid = s_tvalid && !any_err`，錯誤像素不會往下送。
- `S_FILL`：`px_valid = 1`、像素值為 0（`:65`），x/y 照常前進直到最後一個像素；非 SOF 的輸入收下丟掉。

**設定檢查（`:71-72`）：**

```systemverilog
assign cfg_ok = (cfg_width != 16'd0) && (cfg_width <= 16'd2048) &&
                (cfg_height != 16'd0) && (cfg_height <= 16'd65500);   // libjpeg JPEG_MAX_DIMENSION
```

不合法時觸發 `err_pulse[4]`（STATUS bit12），並進入 drop mode（`:92-95`）。

**開始影格（`:96-106`）：** 鎖存 `sh_*`，並預先算好 `w_m1 = WIDTH-1`、`h_m1 = HEIGHT-1`（`:100-101`）。
`start_ok` 還需要 `enc_idle`（`!inflight`，上一個檔案的 TLAST 已被接收），所以任何時候只有一張影格在管線
裡。`active` 輸出（`:74`）給頂層的 soft reset 判斷用。

**設計選擇：**

- 合成填補：錯誤路徑重用正常的影格結束路徑（strip 排空、DCT、flush、補 1、EOI+TLAST），不用在每一級加
  abort。
- 擋住 mid-frame SOF：真實世界常見「前一張影格被截短，下一張的 SOF 提早到」。
  - bug B9：原本 SOF 被消耗，下一張好影格就這樣不見了。
  - bug B12：修 B9 的第一版仍然讓它被握手，`trunc` 情境抓到了。
- 預先暫存 `w_m1`：timing v10，把減法和比較從 TREADY 路徑上拿掉（`docs/design-decisions.md` §8）。

## 2. skid_buf：兩筆的暫存器切片

```systemverilog
assign in_ready  = !v1;                 // rtl/skid_buf.sv:18
end else if (out_ready || !v0) begin    // rtl/skid_buf.sv:26  輸出槽這拍會空出來
```

`in_ready` 只看備用槽 `v1`，是正反器。下游停頓的那一拍，已經送出的那筆資料存進 `d1`（`:36-38`）。每時脈
仍可通過 1 筆。

頂層有五個（`rtl/jpeg_enc_top.sv:113-163`）：guard→CSC、CSC→strip、DCT→量化器、量化器→symbol_gen，
以及新加的 **code FIFO→packer**（`u_sk5`，`:161-163`）。最後這個的目的是把 EBR 的 clock-to-out 和 packer
的 64 位元移位器分到兩級（timing v8）。

## 3. rgb2ycc：libjpeg `jccolor.c`

```systemverilog
assign ce        = !v2 || out_ready;              // rtl/rgb2ycc.sv:23
assign ys  = ry + gy + by + 32'sd32768;           // :34
assign cbs = rb + gb + bb + 32'sd8421375;         // :35  (128 << 16) + 32767
```

這是兩級「全部一起停」管線，有 9 個常數乘法（`:49-57`，乘 32768 只是移位），後面一定接 `skid_buf`。灰階
模式直接把 `[7:0]` 傳過去（`:60`）。

## 4. strip_reader：乒乓 strip buffer 與邊緣複製

**儲存：** 2 bank × 8 行 × 2048 × 24 位元，讀取有暫存（`rtl/strip_reader.sv:21-31`），共 48 個 DP16KD
（`docs/design-decisions.md` §5；核心總共 54 個，見 `reports/ppa.md`）。

**寫入端：** `in_ready = !full[wb]`（`:43`），是正反器。寫完 8 行，或在 EOF 那一行結束時，把該 bank 設成
full（`:46`），並記下這個 strip 的行數（`:150-151`）。

**讀取端：** 依 MCU 順序（bx → comp → r → c）每時脈發出一個讀取，在讀取時夾住座標，做到邊緣複製：

```systemverilog
nbx_m1 <= 9'((({1'b0, width} + 13'd7) >> 3) - 13'd1);   // :80  影格內是常數，晚一拍算好（timing v10）
w_m1   <= width - 12'd1;                                // :81
assign line_c = ({1'b0, r} >= nrows) ? 3'(nrows - 4'd1) : r;   // :103
assign xc     = (xs > w_m1) ? w_m1 : xs;                       // :105
```

**EBR 讀取延遲的 credit：** 4 筆的小 FIFO 加上「已發出、還沒回來」的讀取，總數少於 4 時才發新讀取（`:98`）。
這樣讀回來的資料一定有地方放。

**目前的關鍵路徑**就在這裡：`u_strip.mem ... DOB` → 位元組選擇（`:159-165`）→ `fq` LUTRAM 寫入，5 個 cell，
邏輯 6.5 ns + 繞線 6.5–6.8 ns（`reports/ppa.md`）。

## 5. dct1d / dct2d：libjpeg islow FDCT

### dct1d（`rtl/dct1d.sv`）：12 個常數乘法器，延遲 3

```systemverilog
localparam int SH = (PASS == 1) ? 11 : 15;     // :14
logic signed [17:0] tmp10, tmp11, ...;          // :27  第一級：18 位元蝶形暫存器
e1_q <= e1; p2_q <= p2; ...                     // :67-69  第二級：乘積暫存
o[2] = (e1_q + p2_q + RND) >>> SH;              // :90  第三級：加總 + libjpeg DESCALE
```

- 18 位元：列 pass |d| ≤ 128、行 pass |d| < 2^13（`:25-26`），每個運算元都放得進一個 MULT18X18D。用 32 位元
  時 Yosys 會讓部分乘積佔 2 個 DSP，總數變成 39 個（bug B7）。
- 第二級的乘積暫存是 timing v5 加的：原本乘法、三輸入加法、捨入都在同一拍。
- 沒有 ready，只有 `in_valid → out_valid`。呼叫端在啟動前就保留好目的地，所以內部永遠不必停。

### dct2d（`rtl/dct2d.sv`）

- **level shift 用 MSB 反相**（`:32`）：`{{9{~in_data[7]}}, in_data[6:0]}` 剛好等於 8 位元的 `s − 128`，
  不需要加法器。
- **one-hot lane 寫入**（`:49-60`）：每個 16 位元 lane 用 `generate` 產生自己的寫入致能
  `in_fire && widx == gl`。原本的動態 part-select `col_vec[{idx,4'd0} +: 16]` 被 Yosys 展開成 60 多層的
  carry chain 比較器（bug B16）。
- **列啟動與吞吐量：** `launch_r = (cnt == 8) && !tfull[wbl]`（`:26`），`in_ready = (cnt != 8) || launch_r`
  （`:27`）：啟動那一拍可以同時收下一列的第一個樣本，所以是每時脈 1 個樣本。
- **延遲 3 的對齊：** bank/列號/tag 的管線變成 3 級（`:70-74`）。
- **轉置 bank：** `trow[0:15]`（`:77`），由 Yosys 對應到 LUTRAM（`reports/ppa.md` 的 memory mapping）。行
  向量直接從 8 列取同一欄（`:105`）。
- **行向量先暫存**（`:119-125`）：8 埠 LUTRAM 讀取加行多工器，原本直接接到行 DCT 的第一級（timing v7）。
  現在先存成 `cvec_q`、`lc_q`，再送進 `u_col`。
- **result slot：** `launch_c = tfull[cb] && !slot_busy[lsel]`（`:113`），先保留 slot 才啟動；slot 資訊的
  管線也加長到配合延遲（`:140-142`）。序列化器每時脈輸出 `{tag, u, k, coef}`（`:137`）。

## 6. quantizer：倒數量化，5 級管線

```systemverilog
// 5-stage stall-all pipeline: table read | reciprocal ROM | add correction | multiply | shift+sign   :22
assign ce = !v5 || out_ready;                                        // :25
assign qt_addr = {in_data[23:22] != 2'd0, in_data[21:16]};           // :28  Y 用表 0，Cb/Cr 用表 1
rc2  <= recip_rom(q1);                                                // :59
sum3 <= {1'b0, a2} + {5'd0, rc2[26:16]};                              // :62  |x| + c
p4   <= {16'd0, sum3} * {16'd0, fq3};                                 // :67  一個 MULT18X18D
q5   <= s4 ? 12'(-m[11:0]) : m[11:0];                                 // :70
```

原本是 3 級，倒數 ROM → 加修正值 → 乘法在同一拍（timing v6 之前）。現在每個動作各佔一級。ROM 對應到 EBR
（`reports/ppa.md`：`u_quant ... via $__ECP5_PDPW16KD_`）。量化表的 128:1 非同步讀取在第一級，從
`skid_buf` 的暫存輸出開始。

**為什麼正確：** `golden/quant_recip.py:42-53` 窮舉 x ∈ [−16384, 16384] × Q ∈ 1..255，共 8,356,095 個案例，
0 個不一致，最大乘積 31 位元（`reports/golden_gate.json`）。`test_quant` 再比對 RTL 的 15,168 個係數。

## 7. symbol_gen：zig-zag、DC 差值、run/size 符號

**zig-zag RAM：** 寫入時就換成 zig-zag 位址：

```systemverilog
if (in_fire) zmem[{wb, zz_of_nat(in_data[17:12])}] <= in_data[11:0];   // rtl/symbol_gen.sv:31
```

**三級 fetch（`:34-111`）：**
- F1：讀 RAM（`:94`）。
- F2：用每個分量自己的預測值算 DC 差值（`:52-62`、`:82-92`）。
- F3：算 size（找最高位的 1，`:69-72`）和 magnitude（`:74-75`）。

整條管線用 `cef = !f3v || consume`（`:46`）一起前進。

**狀態機：**

```systemverilog
assign zrl     = f3v && !f3_zero && !f3_dc && (run >= 6'd16);   // :123
assign eob     = f3v && f3_zero && f3_last;                     // :124
assign emit    = f3v && (!f3_zero || f3_last);                  // :125
assign consume = f3v && (!emit || ocan) && !zrl;                // :126
```

非零係數遇到 `run >= 16` 時，先輸出 ZRL、`run -= 16`（`:184-185`），但**不消耗**這個係數，下一拍再判斷一次。
所以 ZRL 只會出現在後面還有非零係數的時候；以零結尾的區塊輸出 EOB。這和 `golden/jpeg_ref.py:179-198` 一致。

**時序故事（bug B4）：**
- v1：idx → RAM 讀取 → DC 差值 → abs → size → mask 全在同一拍，3 個 seed 中 2 個沒通過 50 MHz。
- v2：在 RAM 後面加一級暫存器，Fmax 反而掉到 45.2–46.2 MHz，因為 Yosys 把這個暫存器吸收進 RAM 讀取埠。
- v3：改成三級，52.7–54.0 MHz。

注意：在目前的 `reports/ppa.md` 中，`u_sym.zmem` 由 Yosys 對應到 DP16KD，F1 暫存器成了 EBR 的讀取暫存器。
這正是「接在記憶體後面的暫存器會被吸收」的同一個行為，只是現在後面還有 F2、F3 兩級，所以沒有關係。

## 8. huff_enc：Annex-K 查表

```systemverilog
assign code = dc ? huff_dc(tbl, rs[3:0]) : huff_ac(tbl, rs);   // rtl/huff_enc.sv:20
assign bits = ({11'd0, code[15:0]} << size) | {15'd0, mag};     // :24  碼 + magnitude，≤ 27 位元
assign in_ready  = !ov || out_ready;                            // :29
```

一級暫存器。`out_ready` 是 code FIFO 的 `in_ready = (cnt != 512)`，由正反器決定。

## 9. code FIFO 512×33 + skid：緩衝放在瓶頸之前

```systemverilog
out_fifo #(.AW(9), .W(33)) u_cfifo (...);     // rtl/jpeg_enc_top.sv:158
skid_buf #(.W(33)) u_sk5 (...);                // :162  EBR 輸出 → packer 移位器之間的暫存切片
```

packer 和輸出每時脈只出 1 個位元組，FIFO 要放在瓶頸之前才能吸收局部密集的區塊（bug B5，註解在 `:155-156`）。
改善前 → 後：coffee 512x512 q100 從 1.038 → 1.016 cycles/sample；astronaut 1920x1080 q95 從 1.022 →
1.008（`docs/bug_log.md` B5）。

## 10. bit_packer：64 位元累加器

```systemverilog
assign in_ready  = !flushing && (n <= 7'd36);                           // rtl/bit_packer.sv:36
assign pad_byte  = flushing && (n != 7'd0) && (n < 7'd8);               // :43
else top8 = 8'((acc << (7'd8 - n)) | ((64'd1 << (7'd8 - n)) - 64'd1));  // :47  最後一個位元組補 1
acc <= (acc << len_in) | {37'd0, bits_in};                              // :70
```

- `n <= 36` 才收碼：36 + 27 = 63，不會溢位（P2；`ifdef FORMAL` 內也有直接斷言，`:86`）。
- 輸出有暫存（`:62-68`），每時脈最多 1 個位元組。
- `ifdef FORMAL` 的 debug 埠（`:15-21`，含新增的 `dbg_byte`）給形式驗證的 P6/P7 用。

## 11. byte_stuffer：0xFF 後面插 0x00

```systemverilog
assign in_ready  = ce && !zero_pend;                                          // rtl/byte_stuffer.sv:19
if (in_byte == 8'hFF) begin ... zero_pend <= 1'b1; saved_last <= in_last;     // :37-40
```

送出 0xFF 的下一拍插入 0x00；如果最後一個 scan 位元組剛好是 0xFF，`last` 會移到插入的 0x00 上（`:32`）。
`test_scan` 刻意包含 `noise_8x8_seed12_pad_ff` 這個情況（`reports/unit_tests.json`）。

---

## 12. out_fifo：通用 FIFO（code FIFO 與 2 KB 位元組 FIFO）

```systemverilog
assign in_ready = (cnt != (1 << AW));                       // rtl/out_fifo.sv:22
assign rd       = (cnt != 0) && (!out_valid || out_ready);  // :24
if (rd) out_data <= mem[rp];                                // :31  用 EBR 輸出暫存器做 FWFT
```

位元組 FIFO（2048 × 9 = 1 個 DP16KD）在送 328 / 623 位元組標頭時，先接住前幾個區塊的 scan。`cnt` 不含
輸出暫存器那一筆，所以實際容量是 2^AW + 1。

---

## 13. out_mux：兩級標頭預取、scan、EOI

狀態機：`S_IDLE → S_HDR → S_SCAN → S_EOI0 (FF) → S_EOI1 (D9, TLAST)`（`rtl/out_mux.sv:28`）。

**兩級預取（`:34-75`，timing v4）：**

```systemverilog
assign issue = (state == S_HDR) && (hidx <= hlast);         // :40
ent_q <= mode ? hdr_444(hidx) : hdr_gray(hidx);             // :72  第 1 級：ROM（對應 DP16KD）
hq    <= hbyte;                                             // :73  第 2 級：解碼 + 128:1 量化表多工器
assign take = ce && (state == S_HDR) && hq_v;               // :60
assign gce  = !hq_v || take;                                // :61  預取管線自己的「全部一起停」
```

ROM 每筆 10 位元：`ent_q[9:8]` 表示常數、量化表值（DQT 依 zig-zag 順序，`qt_addr = {ent_q[6], nat_of_zz(...)}`，
`:41`），或高度／寬度（`:43-54`）。原本 ROM → zig-zag → 量化表多工器 → `m_tdata` 全在同一拍，是 v3 之後的
關鍵路徑。現在拆成兩級，由 `sent` 計數器（`:98-99`）決定何時進入 `S_SCAN`。

**輸出握手：** `ce = !m_tvalid || m_tready`（`:57`）。`m_tdata/m_tlast/m_tvalid` 都是暫存器，所以停頓時資料
不會變；TLAST 只出現在 D9（`:117`）。

## 14. axil_regs：AXI4-Lite

```systemverilog
assign wr      = awvalid && wvalid && !bvalid;                         // rtl/axil_regs.sv:46
sticky <= soft_clear ? 5'd0 : (sticky | err_pulse);                    // :67
6'h08: sticky <= (sticky & ~wdata[12:8]) | err_pulse;                  // :86  W1C，同拍的新錯誤不會被清掉
if (soft_clear) sticky <= 5'd0;     // soft reset wins over a same-cycle STATUS write   :92
6'h08: rdata <= {19'd0, sticky, 7'd0, busy};                           // :103  bit8..12
```

- WIDTH/HEIGHT 改成 16 位元（`:76-77`），讓 2049 以上的值也讀得回來、可以被檢查（bug B11）。
- `:92` 的優先順序修正來自 bug B17 repro 3：同一拍的 STATUS 寫入原本會留下 sticky bit。

## 15. jpeg_enc_top：soft reset 延後套用、量化表、計數器

**soft reset 延後套用（`rtl/jpeg_enc_top.sv:64-80`）：**

```systemverilog
assign soft_apply = soft_pend && !inflight && !g_active && !frame_start;   // :70
always_ff @(posedge clk) rst_c <= rst || soft_apply;                       // :80
.cfg_enable(cfg_enable && !soft_reset && !soft_pend && !rst_c), ...        // :105
.busy(inflight || soft_pend), .soft_clear(soft_apply)                      // :60
```

- 寫入 CTRL.soft_reset 只會設定 `soft_pend`，等到 guard 閒置、最後一個 TLAST 被接收後才真正重置。所以絕不會
  截斷封包（bug B10：原本立刻重置，TVALID 在停頓時掉下來，殘留的標頭還被黏到下一個檔案上）。
- guard enable 的三項條件（bug B17）：
  - `!soft_reset`：`cfg_enable` 和 `soft_reset` 在同一次寫入中出現時，enable 比 `soft_pend` 早一拍生效。
  - `!soft_pend`：pending 期間擋住新影格。
  - `!rst_c`：`rst_c` 有暫存，重置那一拍 `soft_pend` 已經是 0，等待中的 SOF 原本會溜進來。
- 重置的範圍：管線、計數器（`:191-200` 用 `rst_c`）和 sticky bit（`soft_clear`）；設定暫存器和量化表保留
  （量化表用 `rst`，`:90`）。
- STATUS.busy 在 pending 期間也是 1（`:60`），軟體可以輪詢。

**量化表：** 128 × 8 位元正反器，1 個寫入埠、2 個非同步讀取埠（量化器 `:140`、標頭 `:181`）。

**計數器：** `STALL_CYCLES` 計輸入 `TVALID && !TREADY` 的拍數（`:209`）；`inflight` 由 `frame_start` 設定，
由 TLAST 握手清除（`:202-218`）。

## 16. golden model：`golden/jpeg_ref.py`、`golden/quant_recip.py`

- 全部用 Python int 或 NumPy int64，並斷言 dtype（`:5`、`:132`、`:150`）。
- `fdct_1d`（`:98`）逐行對應 `jfdctint.c`，RTL 的 `dct1d` 用相同的變數命名，方便對照。
- `quantize`（`:140`）是精確除法，`pad_plane`（`:158`）是邊緣複製，`block_symbols`（`:179`）是 ZRL/EOB 規則，
  `pack_bits`（`:215`）處理補 1 和填充，`headers`（`:247`）產生 marker。
- `encode()` 回傳每一級的 tap（`:307`），cocotb 單元測試逐級比對。

**關卡（`scripts/golden_gate.py`）：** (a) 解析 Pillow 檔案的 marker 排列（`:43`）；(b)(c) 每個案例
golden SHA == Pillow SHA（`:62`）；(d) 窮舉證明（`:103-104`）。`reports/golden_gate.json`：243 個案例，
0 個不一致。

## 17. Verilator harness：`tb/verilator/harness.cpp`

- 腳本語言：`W` / `R` / `FRAME [ERR kind idx]` / `WAIT_IDLE`。錯誤種類有 midsof|short|long|nosof|**trunc**
  （`:201-202`）。`trunc` 在某個像素後切斷影格，讓下一個 FRAME 的 SOF 提早出現（`:146`）。
- 輸入：TVALID 空隙，但「一旦拉高就不會掉」（`:371`）。
- 輸出 TREADY：100/90/50/10 每拍隨機；bursty 是隨機開 0..200 拍、關 64 拍（`:386`）。輸入和輸出用不同的
  亂數流（`:272`）。
- 每拍的協定檢查：停頓時 TVALID 掉下來或資料改變就失敗（`:409-411`）；TLAST 必須正好在 FF D9 上（`:447`）。

## 18. 回歸、協定、fuzz 腳本

- **`scripts/run_cases.py`：** 和 golden、Pillow 都比對，標頭和 scan 分開判斷（`compare`，`:185`）。另外
  檢查 BYTES_OUT、STATUS（`:227`）、FRAMES、ERRORS。campaign 規則在 `plan()`（`:251`）：full 是 5 種
  TREADY × 3 個 seed，quick 只跑 100 和 bursty。目前的 `reports/sim_summary.json` 是 quick：332/332 次執行、
  166/166 個案例。
- **`scripts/run_protocol.py`：** 16 個情境（`:43-80`），包括 4 個 `midsof_trunc_*`、`badcfg_width2049`、
  2 個 soft reset。檢查 sticky bit 剛好等於注入的錯誤（`:168`），W1C 寫 0 不變、寫 1 清除（`:176`）。結果在
  `reports/protocol.md`，16/16。
- **`scripts/fuzz.py`（第二次獨立審查寫的）：** 每個 seed 串流 12 段隨機內容：模式、尺寸、量化表、影像、
  TREADY、TVALID 空隙、注入錯誤、不合法的 WIDTH/HEIGHT、soft reset（包括「enable=0 時 SOF 在等，然後做
  soft reset」，`:191-197`）。每張好影格都必須等於 Pillow；計數器和模型比對（`:239-242`）。
  `scripts/fuzz_campaign.py` 平行執行，`make fuzz` 設定為 500 個 seed（`Makefile:50`）。目前的
  `reports/fuzz.json` 是 100/100 個 seed 通過。審查時自己跑的約 11,000 張影格找到了 bug B17 的三個 repro。
- **`tb/cocotb/run_all.py`：** 7 個單元測試，全部通過（`reports/unit_tests.json`）。
- **`scripts/coverage.py`：** 先重建覆蓋率 harness，避免量到舊的 binary（bug B15）。行覆蓋率 95.86 %
  （`reports/coverage/summary.md`）。

---

## 19. 形式驗證：`formal/fv_packer_stuffer.sv`

**假設：** 輸入碼合法（1 ≤ len ≤ 27，高位為 0），停頓時保持不變；輸出 ready 任意。

**性質：**

```systemverilog
assert (8'(bits_in + pad_bits) == 8'(bytes8 + {1'b0, dbg_n}));   // P1 位元守恆 mod 256     :78
assert (dbg_n <= 7'd63);                                          // P2                      :79
(* anyseq *) logic pick; (* anyseq *) logic [4:0] pick_off;       // P6 挑一個任意位元        :88-89
assert (kpos < dbg_n);                                            // P6 永不遺失              :112
assert (dbg_byte[3'(kpos + 7'd8 - dbg_n)] == kv);                 // P6 值正確                :114
if (!init && dbg_emit && dbg_pad) assert ((dbg_byte & padmask) == padmask);   // P7 補位全為 1  :118
if (!init && s_fire && prev_ff) assert (s_byte == 8'h00);         // P3                      :129
assert (s_byte == q[qr][7:0]);                                    // P4 去填充後等於 packer 輸出 :154
if (past_ok && psv && !psr) assert (s_valid && s_byte == psb && s_last == psl);   // P5      :172
```

**P6 的設計：** 在任意一個被接收的碼中挑一個任意位元，記下它的值 `kv`，以及它在累加器有效位元中的相對位置
`kpos`（`:95-106`）。之後每收一個碼 `kpos += len`，輸出它的那個位元組必須在對應的位置帶著 `kv`。只追蹤相對
位置、不用絕對計數器，狀態空間就是有限的，`abc pdr` 才能做無界證明。

**為什麼加 P6/P7（bug B13）：** 審查發現「補 0」和「每個位元組翻轉 bit 0」兩個 mutant 都能通過 P1–P5：P1 只
數位元數，P4 只拿 stuffer 和 packer 自己的輸出比對。

**mutant（`scripts/formal_check.py:46-54`）：** 不填充、在 n==20 時掉 8 位元、補 0、翻轉 bit 0，四個都必須
FAIL。

**結果：** `reports/formal.md`（15:22 執行）：真實 RTL 的 `abc pdr` PASS（244 秒，無界證明）。smtbmc/z3 BMC 深度 8 交叉檢查 PASS（845 秒）。4 個 mutant 全部 FAIL（各 1–4 秒）。

## 20. v3.0 解碼器：`rtl/dec/`

資料流（`rtl/dec/jpeg_dec_top.sv`）：

```
s_axis 位元組 ─▶ dec_parser ─(scan 位元組，已去除 FF00；遇到 marker/TLAST 即結束 scan)─▶ dec_huff
                   │ DQT/DHT/SOF/SOS                                                    │ {k, 值} 紀錄
                   ▼                                                                    ▼
                 量化表、Huffman BITS/HUFFVAL                                 dec_idct：反量化 → islow
                                                                              column pass → row pass
dec_out：Y 16 行 ×3 槽、Cb/Cr 8 行 ×4 槽 strip ◀─ 每區塊 64 個樣本 ◀───────── + range limit
   ─▶ h2v2 fancy 升取樣（列緩衝）─▶ YCbCr→RGB（jdcolor 常數）─▶ skid ─▶ m_axis 像素
```

**dec_parser（`rtl/dec/dec_parser.sv`）：** 逐位元組的 FSM。DQT 直接寫入量化表；DHT 在讀 BITS 的同時追蹤
canonical code（`hcode`），遇到 code space 溢位或 DC 符號 > 15 就把該表標成 bad（`hbad`）。libjpeg 只在
scan 真正用到該表時才報錯（bug B30），本 FSM 的行為相同。SOS 之後進入 S_CHK：把所有檢查結果（取樣因子、
分量數、表是否存在／有效、長度欄位）存進暫存器，S_WAIT 再根據 `chk_code` 決定要報錯，或等輸出端閒置後
發出 `scan_start`。這一級是為了時序加的（B31）。S_SCAN 去除 `FF00`，任何其他 marker 或 TLAST 都會結束
scan。發生錯誤時一律吃到 TLAST 為止（S_DRAIN）。

**dec_huff（`rtl/dec/dec_huff.sv`）：** 64 位元的 MSB 對齊視窗，每個 clock 最多補一個位元組。scan 結束後
補 0（和 libjpeg 相同）；用到補出來的位元就算截斷錯誤。每個符號花兩個 clock：
- **phase A：** 用暫存的 `sel` 從 FF 表選出 16 組 `maxcode` 和 `valptr-mincode`，16 個比較器同時比較，
  one-hot 找出最短命中長度，再由 AND-OR 樹得到 `len` 和 8 位元的 `vidx`。
- **phase B：** 讀 HUFFVAL 得到 `rs`；同時把 refill 位元組直接放到 `<< len` 之後的位置，最後只剩
  `<< size`。索引超過 63 時寫在位置 63 並結束區塊，類別 12–15 照常解；這些都和 libjpeg 的 jdhuff.c 相同
  （B33），沒有碼相符時當作符號 0、長度 17（和 libjpeg 一樣，B37），所以 scan 錯誤只剩「截斷」，而且在 phase B 一開始就由暫存器得知。

DC 預測和 EXTEND 放在紀錄級（下一個同分量 DC 至少在 4 拍之後）。

**dec_idct（`rtl/dec/dec_idct.sv`、`idct1d.sv`）：** 係數依 zig-zag 位置寫入兩個區塊 bank（64×16 位元 +
有效遮罩），反量化結果取低 16 位元。column pass 每拍送一行給 `idct1d #(PASS=1)`，DESCALE 11 位後存入 18 位元
workspace。row pass 用 `idct1d #(PASS=2)`。算法照 libjpeg-turbo 的 AVX2 版，而不是 C 版（B34）：
- 反量化取低 16 位元；
- in0±in4 和奇數項的前置和在 16 位元內回繞；
- column 結果飽和到 16 位元；
- 輸出飽和到 -128..127 再加 128；
- 若整個區塊 row 1..7 的係數全為 0，就改走 in0 << 2 的 16 位元捷徑（由係數遮罩判斷）。`idct1d` 是 4 級管線，12 個常數乘法器。注意：所有選擇都寫成「常數索引迴圈 +
比較 3 位元選擇訊號」，因為 Yosys 0.33 會把 `x[16*(8*r+ccol) +: 16]` 這種可變 part-select 展開成全寬 barrel
shifter（B28：11 萬個 LUT4）。

**dec_out（`rtl/dec/dec_out.sv`）：**
- **Y strip：** 3 槽 × 16 行 × 2048；Cb/Cr：4 槽 × 8 行 × 2048。
- **升取樣（4:2:0）：** 對每個輸出列，依序讀 near/far 兩列色度，算 `3*near + far` 的 column sum，再用
  `(3a+b+8)>>4`（偶數 x）和 `(3a+b+7)>>4`（奇數 x）寫入 2 bank 的列緩衝。上下邊界複製第一列／最後一列；
  色度寬度 ≤ 2 時改用複製（h2v2_upsample）。
- **輸出級：** 讀 strip → 暫存 → jdcolor 定點乘法 → clamp → skid → m_axis。frame 的最後一個 EOL 被接受時
  發出 `frame_done`。

**驗證腳本：**
- `scripts/run_dec_cases.py`：所有檔案 × 5 種 TREADY 模式，與 Pillow 逐像素比對。
- `run_dec_roundtrip.py`：RTL 編碼器輸出再用 RTL 解碼。
- `run_dec_corrupt.py`：1000 個 seed，截斷或 bit flip，後面接一個正常檔。
- `run_dec_backpressure.py`。
- `run_dec_directed.py`：壞表、取樣因子、各種不支援格式、截斷，每項都測「中間閒置」和「背靠背」兩種順序。
