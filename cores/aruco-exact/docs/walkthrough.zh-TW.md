# 逐模組導讀

建議講解順序：先講「為什麼要精確」與 oracle，再沿著資料流走一遍 RTL，最後講驗證。

## 0. Golden model：先讀 oracle 的原始碼，再黑箱驗證
- `golden/aexact/athresh.py`：adaptive threshold 的整數模型。平均值 = `(S + (A-1)/2) div A`（A=k² 為奇數，不會剛好 .5）；`THRESH_BINARY_INV` 用 `idelta = floor(C)`；邊界 clamp（BORDER_REPLICATE）。
- `golden/aexact/contours.py`：OpenCV 5.1 的 **TRUCO** 邊界追蹤（`contours_truco.cpp`）單 strip 移植。重點：
  - 像素只有 4 種狀態（0/255/100/200）→ 2 bit 剛好。
  - 外輪廓從搜尋方向 5（SW）開始、洞輪廓從 1（NE）開始；洞輪廓有「第一個非零鄰居必須是 NE」的快速檢查。
  - 標記規則：`search<=1 或 dir<=search-2` → 標 100（右側走過），否則若是 255 → 標 200。
  - 終止：回到起點且方向等於起始方向。輸出順序是發現順序的**反向**。
- `golden/aexact/approx.py`：`approxPolyDP` 逐行移植。所有中間值都是 double 裡的整數（精確），只有 eps 是真正的 double → 用 `fp64.py` 的整數模型（RNE 乘法 + int→double + 位元比較）。
- `golden/aexact/driver.py`：CPU 端。float32 運算順序照 C++；stable sort；分組；邊界距離只套用在 group leader；深度樹；字典比對（CellBitMasks 的 not0/not1 規則）。
- `tests/g1_oracle.py`：每一級都拿 OpenCV 當 oracle，0 mismatch 才算過。

## 1. `rtl/ae_athresh.v`：三個視窗的 adaptive threshold
- 24 列的 line buffer（4 列共用一個 32-bit RAM word，6 個 EBR），每個視窗各自的 column sum（clamp 過的虛擬列序列）＋水平 running sum。
- 平均值用每個 k 的 (add, mul, shift) 常數（`scripts/gen_athresh_magic.py` 對每個 S 窮舉驗證）；一般常見的 16-bit 寫法在 k=5..21 會錯。
- 下緣、右緣需要串流沒有給的資料 → 模組自己產生 replicate 的列/行（這時 `s_tready` 拉低）。
- 短畫面（SOF 提早來）：用 0 補完目前畫面、`err_short_frame` 計數，下一張畫面不受影響。
- 每張畫面 cycles = R·max(W,3) + H·max(W+R,3) + 10，R=(k_max−1)/2；320×240 約 83k cycles。

## 2. `rtl/ae_fbuf.v`：ping-pong 狀態記憶體
- 3 個 plane（每個視窗一個）× 2 sides，每個 plane-side 切成 6 個 bank：`(y mod 3) × (word 奇偶)`，一個 word = 8 像素 × 2 bit。
- 這樣一次存取就能拿到 3×3 鄰域：y−1/y/y+1 在不同 row-bank，word w 與 w±1 在不同奇偶 bank。
- 寫入端（athresh）寫 `wside`，追蹤端讀寫 `tside`；寫完一張畫面且三個 tracer 都 idle 才交換。形式驗證證明兩端不會同時用同一個 side。

## 3. `rtl/ae_tracer.v`：邊界追蹤引擎（核心）
- 掃描：以 word 為單位跳過背景/前景 run（每 clock 8 像素），遇到 run 邊界才逐像素判斷。
- 追蹤：每一步讀 3×3 鄰域 → 依搜尋起點做 8 方向優先選擇 → 寫回目前像素的標記 → 移動。
- 被拒絕（太小/太大）的輪廓也一定要走完、標完，否則後面輪廓的起點會不同。
- MAX_CONTOURS 溢位：停止掃描該 plane、footer 設旗標（已輸出的候選仍有效）。

## 4. `rtl/ae_polyfit.v` + `ae_fp64mul.v` + `ae_i2d.v`：多邊形近似與四邊形篩選
- 點緩衝 ping-pong（MAX_PTS=2048），收下一個輪廓的同時分析上一個。
- 先做周長（點數）檢查；eps = fl(n·rate)、eps² 由循序 double 乘法器算出（13 clocks）。
- Douglas–Peucker：三次最遠點搜尋＋顯式 slice stack，內迴圈 1 點/clock；`written+stacked > 9` 時提早結束（clean-up 最多移除 ceil(n/2) 點，所以 ≥10 點不可能變 4 點）。
- clean-up、convex（整數）、角點最短距離（int < fl(c²)）。
- 輸出 4 角點（approxPolyDP 順序）、點數、序號、near_border 旗標。

## 5. `rtl/ae_candmux.v`、`rtl/ae_csr.v`、`rtl/aruco_frontend.v`
- candmux：三個視窗各自保序、輪流輸出，全部 done 後送 footer（TLAST）；形式驗證證明 AXI4-Stream 穩定性。
- CSR：AXI4-Lite，設定在 SOF 被擷取進 4-deep FIFO 隨畫面走（寫入端、追蹤端各有讀指標）——這裡在系統測試抓到兩個 bug（bug_log #2、#3）。
- 頂層：back end 一次只處理一張畫面（`backend_busy` 擋住下一次 swap），簡化 footer 正確性。

## 6. 驗證怎麼講
1. 外部 oracle（OpenCV）→ golden：G1。
2. golden → 每個 RTL 區塊：單元測試、隨機 back-pressure、mutation。
3. 系統：RTL beats 對 golden，RTL＋driver 對 `detectMarkers`（G2/G3）。
4. 形式驗證：side 安全、位址範圍、AXIS 穩定。
5. 對抗式審查：抓到「形式性質其實是空的」「Makefile 假通過」「early-exit 證明差一」等。
