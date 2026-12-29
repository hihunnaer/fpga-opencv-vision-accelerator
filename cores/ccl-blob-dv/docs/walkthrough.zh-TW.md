# 逐模組導讀

建議講解順序：資料流 → cca_core 的四個暫存器與一次 union → stall 成本表 → 驗證方法各自抓到什麼。

## 0. 整體資料流（rtl/ccl_top.sv）
```
s_axis(8b, TUSER=SOF, TLAST=EOL) → frame_guard(+binarize) → skid → morph_open3 → skid → cca_core
   → record_fifo → m_axis_blob(32b)        axil_regs ←→ 所有模組的 config / status
```
* 兩個 `axis_skid` 是時序上的切點：guard、morph、core 的 valid/ready 與解碼邏輯不會串成一條長組合路徑（第一次 P&R 只有 38 MHz，原因之一就是這條鏈）。
* 「一次只處理一張畫面」：frame_guard 要等 core 把上一張的 EOF marker 推進 FIFO（`frame_done`）才接受下一個 SOF。好處是 config 在 SOF 鎖存後整張畫面都不變，「每張畫面恰好一個 marker」也變成可證明的性質。

## 1. frame_guard.sv（前端守門 + 二值化）
* 狀態：IDLE / IN_FRAME / DROP。用自己的 (gx, gy) 計數器對照 WIDTH/HEIGHT 判斷 early EOL、late EOL、mid-frame SOF。
* 出錯時送出一個 **abort beat**（不帶像素），它跟像素走同一條路到 core，core 用 discard 模式跑 EOF scanner（清表、不輸出 blob），送出 `framing_err=1` 的 marker。
* binarize 是純組合：`MASK_MODE ? tdata[0] : (tdata > THRESH) ^ POLARITY`，嚴格大於，與 cv2.THRESH_BINARY 一致。
* WIDTH/HEIGHT 在鎖存時夾在 1..MAX_W（regtest 模式寫 0xFFFF 驗過）。

## 2. morph_open3.sv（3x3 opening）
* 兩個相同的 `morph_stage3`：erode（AND，邊界外視為 1）→ dilate（OR，邊界外視為 0），等同 `cv2.morphologyEx(MORPH_OPEN)` 的預設邊界。
* 每級在 (W+1)x(H+1) 的格子上走：第 W 欄與第 H 列是「框外」位置，不吃輸入，這就是最後兩行能自己 drain 出來的方法。
* 兩條 1-bit line buffer 合併成一個 2-bit 寬的 `sdp_ram`（每級 1 顆 DP16KD）。

## 3. cca_core.sv（核心，重點）
### 3.1 資料結構
| 名稱 | 大小 (product) | 內容 |
|---|---|---|
| LB | 1024 x 12b SDP | 上一列每個像素「寫入當下」的 label（可能已過時） |
| MT | 4096 x 12b SDP | merger table，`MT[l]` = parent，`MT[l] == l` 表示 root，且永遠 `MT[l] <= l` |
| FT | 4096 x 121b SDP | {area, xmin, xmax, ymin, ymax, sum_x, sum_y}，只寫 root |
| A,B,C,D | 暫存器 | 視窗：左上、上、右上、左；**永遠是 root**（SVA `a_window_roots` 每拍檢查） |

### 3.2 一個像素的決策（S_PIX，1 個 cycle）
```
X = D ? D : A                       // 和 C 可能是不同 component 的只有這一個
label = D ? D : A ? A : B ? B : C ? C : 新 label
union  iff  C != 0 && X != 0 && C != X   → lo = min, hi = max, MT[hi] = lo, FT[lo] += FT[hi]
```
* 為什麼一個像素最多一次 union？B 若非 0，它和 A、C、D 都 8-相鄰，所以 X == B == C。所以 union 時 B 必為 0，hi→lo 的替換只會影響 C：`A' = B, B' = union ? lo : C`。
* run（同一列連續前景）的特徵先放暫存器，run 結束（遇到背景或 EOL）才 RMW 進 FT[root]，叫 flush。
* 下一個像素的 C'：LB[x+2] 的 raw label 若和目前 C 的 raw 相同，就直接沿用（已解析）；不同才做 find。

### 3.3 Stall 成本（spec §3.3；golden model 以相同成本計數，STALL_CYCLES 逐張相等）
| micro-op | cycles | 為什麼 |
|---|---|---|
| union | 4 | 讀 FT[hi]、讀 FT[lo]、資料先打一拍暫存（時序）、寫回 |
| flush | 3 | 讀、暫存、寫 |
| find | depth + 3 | 讀；推測性追鏈（`mt_ra = mt_q`，RAM 輸出直接當下一個位址）；每一跳在暫存資料上判斷；depth>=2 時最後一拍寫回 compression |
| row prep | 4 + finds | 讀 LB[0..2] 並預取 LB[3] |

### 3.4 時序收斂的關鍵（從 38 MHz 到 82-83 MHz）
ECP5 DP16KD 不開輸出暫存器時 clk-to-out 約 5.8 ns，所以原則是「RAM 輸出後面只能接暫存器或很淺的邏輯」。細節見 docs/design-decisions.md §4。

### 3.5 overflow
`next_label == MAX_LABELS` 時還要配新 label → `overflow=1`，該像素當背景處理；scanner 用 discard 模式，marker 帶 overflow 旗標、不輸出 blob。畫面一定是「對的」或「被標記」，絕不默默給錯。

## 4. eof_scanner.sv
* 走訪 label 1..N：SC_CHK 只把 MT/FT 讀出值存進暫存器，SC_DEC 才判斷（root 且 area >= MIN_AREA → 5 beats），同時預取 l+1。
* 每個 label 都寫回 0（清表），下一張畫面不需重置（窮舉測試就是不重置、連續串流）。

## 5. axil_regs.sv / record_fifo.sv / axis_skid.sv
* AXI4-Lite：AW 和 W 可任意先後（hold 暫存器），byte strobe，STATUS 為 sticky W1C。
* FIFO 的 s_ready / m_valid 都是暫存器輸出，避免 m_ready → scanner → RAM 位址的組合路徑。

## 6. 驗證：各方法各自的角色
| 方法 | 檔案 | 抓什麼 |
|---|---|---|
| golden model + OpenCV/BFS gate | golden/, scripts/gate_bfs.py | 模型本身先被外部 oracle 驗證 |
| core unit | tb/core/ | 精確順序、labels_used、STALL_CYCLES（抓到 BUG-1） |
| 窮舉 | tb/verilator --exhaustive | 所有 4x4/5x4/5x5 畫面，不重置連續串流（狀態洩漏） |
| volume | scripts/volume.py | 大圖、真實影像、overflow、malformed、隨機握手 |
| concurrent SVA | tb/sva/ccl_sva.sv | 內部不變量（MT[l]<=l、FT 只寫 root、視窗是 root、每張一個 marker） |
| pyuvm | tb/pyuvm/ | UVM 方法論、功能覆蓋率收斂 |
| formal | formal/ | 小參數下對所有輸入證明不變量 |
| mutation | mutation/ | 量化每個方法實際貢獻 |
