# ccl-blob-dv：經完整驗證的串流斑點分析器

**在所有 5x5 二值影像（33,554,432 張，不重置、連續串流、concurrent SVA 同時運作）上，結果與 `cv2.connectedComponentsWithStats`（8-連通）完全一致；10,365 張 volume 畫面（825,483 個 blob）也全部一致。**

**v2.0** 新增 LiDAR range-image 前端（地面分割 + 不需要 atan 的 link 判準），接上新的 link 閘控 union-find 核心並輸出 3D 物件紀錄：見下方 [v2.0](#v20lidar-range-image-前端) 一節與 [docs/spec_v2.md](docs/spec_v2.md)。

這是一個用 SystemVerilog 寫的 single-pass union-find 連通元件標記器（AXI4-Stream 輸入、blob 紀錄輸出、AXI4-Lite 控制），驗證收斂的方法包括：pyuvm（UVM 方法論）、bind 上去的 concurrent SVA、窮舉、SymbiYosys 形式驗證，以及逐方法的 mutation kill matrix。

| 證據 | 結果 |
|---|---|
| 窮舉：3x3、4x4、5x4、5x5、6x4、8x3、7x3、1x20、20x1 的每一張畫面（連續串流不重置、SVA 開啟）對獨立 C++ BFS | **7,130 萬張，0 mismatch**（5x5 在 v2.1 乾淨室重跑中 214 秒，4 vCPU） |
| Volume：對 OpenCV（前端用 cv2.threshold / morphologyEx 獨立產生）與 cycle-exact model，隨機 TVALID/TREADY | 10,365 張、825,483 個 blob，**0 mismatch**；STALL_CYCLES 10,350/10,350 張完全相等 |
| 極端案例 | 恰好 4,095 個 label 正確；4,096 個 → overflow 旗標且下一張正確；深度 299 的 union-find 鏈；1024x1024 畫面；20 張格式錯誤畫面 |
| pyuvm（MAX_LABELS=256 版本） | 73/73 功能覆蓋 bin（100%），2,376 張，0 mismatch，6 個 seed |
| Concurrent SVA（Verilator `--assert`、`bind`） | 所有 Verilator 回歸 0 失敗；所有 cover property 皆命中 |
| Code coverage | line 98.2%、toggle 92.5% |
| Formal（SymbiYosys，6 寬小參數） | 見 [reports/formal.md](reports/formal.md) |
| Mutation（yosys `mutate`，cca_core + eof_scanner） | 見 [reports/mutation.md](reports/mutation.md) |
| ECP5 LFE5U-85F-6（產品版：1024 寬、4096 label） | 2,853 LUT4、34 DP16KD、0 DSP；**5 個 seed 為 79.7–85.5 MHz**（75 MHz gate 通過；100 MHz 目標未達成） |

![由 RTL 波形繪製的 union-find 合併動畫](docs/img/uf_merge_w.gif)

> **和既有作品的差別**：Sobel HLS 是無狀態的視窗濾波；rtl-portfolio 在小型 datapath 上量測 mutation 與 coverage；pcb-aoi 用 Python 找瑕疵。這個專案的 DUT 有真正依資料而變的狀態（merger table、罕見的合併鏈、label 用盡、跨畫面的狀態），重點是「哪種驗證方法抓哪類 bug」，用 kill matrix 量化，而不是 line buffer。

## 架構
請見英文 README 的架構圖與 [docs/spec.md](docs/spec.md)。重點：
* 視窗暫存器 A/B/C/D 永遠是 root；row buffer 存 raw label，只在 raw label 改變時做 find。
* union by smaller root、union 時合併特徵、first-hop path compression、每個像素最多一次 union。
* 只用 simple dual-port RAM，所有寫入由一個 stall FSM 序列化；每個 micro-op 成本固定（union 4、flush 3、find depth+3、row prep 4），所以 golden model 能精確預測 STALL_CYCLES。
* 設計取捨：[docs/design-decisions.md](docs/design-decisions.md)；逐模組導讀：[docs/walkthrough.zh-TW.md](docs/walkthrough.zh-TW.md)。

## 驗證
* 測試計畫（需求 → 檢查 → 方法 → 狀態）：[docs/verification_plan.md](docs/verification_plan.md)
* 收斂總表：[reports/verification_closure.md](reports/verification_closure.md)
* Bug log（RTL、checker、spec 的真實 bug 與最先抓到的方法）：[docs/bug_log.md](docs/bug_log.md)
* pyuvm 與 SV-UVM 對照：[docs/pyuvm_vs_sv_uvm.md](docs/pyuvm_vs_sv_uvm.md)

RTL 在 scikit-image 範例照片與合成 PCB 瑕疵遮罩上的 blob 輸出（每格都與 OpenCV 比對一致）：`make figures` 會產生
`docs/img/overlays.png`。這張圖**沒有放進版本庫**，因為它含有 scikit-image 的範例照片，其中 `page` 沒有標明授權
（見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）；照片是執行時從已安裝的 scikit-image 套件讀取。

## 應用：PCB AOI 硬體後端（stretch）

`apps/pcb_aoi/pcb_aoi.py`（`make pcb_aoi`）把本核心接到傳統參考影像比對的 PCB 檢測流程（即作者另一個 pcb-aoi 專案的作法；未沿用該專案程式碼）。
合成 640x480 板子含 7 種瑕疵：缺孔、鼠咬、斷路、短路、毛刺、多餘銅、針孔。參考與待測影像各有各的模糊、雜訊與光照漸層。
`|test - ref|` 以 AXI4-Stream 送進 `ccl_top`（THRESH=70、3x3 opening、MIN_AREA=8），軟體再依框內銅箔分類。

| 檢查（100 塊板、535 個瑕疵） | 結果 |
|---|---|
| RTL blob 清單 == cv2.threshold → morphologyEx → connectedComponentsWithStats 流程 | 100/100 塊板完全相同 |
| 每個瑕疵恰被一個 RTL 框命中／誤報 | 535/535／0 |
| 分類 == 注入類型（7 類） | 535/535 |

圖：`docs/img/pcb_aoi.png`、`docs/img/pcb_aoi.gif`。不做影像對位（兩張影像逐像素對齊）。

## Stretch：label 回收 + iCE40 UP5K VGA60 示範

另做一顆核心 `cca_core_rc` / `ccl_top_rc`（v1 的 RTL 完全不動）：每個 blob **一完成就立刻送出**——也就是在第一個不含它任何像素的列結束時（Bailey & Johnston 2007／Klaiber 等 2016 的作法）——並把它用過的 label（含被合併掉的）歸還到 free list。label 記憶體改由影像**寬度**決定：任何時刻同時存活的 label 最多 **floor((3W+1)/4)** 個，所以 1,024 個 label（只有 v1 FT 的四分之一）就能處理 1024x1024 以內的影像（高度 H <= MAX_W：列計數器只有 log2(MAX_W) 位元），畫面能容納的 **每一個 blob** 都會輸出——每張最多 262,144 個；blob 數量不受 label 記憶體限制。規格與所有和 v1 的差異：[docs/spec_rc.md](docs/spec_rc.md)；設計取捨：[docs/design-decisions.md](docs/design-decisions.md) 第 10、11 節。

| 證據（label 回收核心） | 結果 |
|---|---|
| 存活 label 上界 | 引理（紙上證明）＋ `scripts/live_bound_proof.py`：T+A+A 的最大值 = floor((3W+1)/4)，W = 1..1024 逐一用動態規劃精確驗證，並以有理數位能函數憑證證明**所有 W** 皆成立；每個 W 都可達到 |
| Model `golden/ccl_model_rc.py`（位元、順序、cycle 皆精確）對 OpenCV | 320 張、39,371 個 blob、0 mismatch（單一持續狀態的 model）；逐列引理檢查 5,592,970 次；1024x64 與 1024x1024 間距 2 點陣（16,384／262,144 個 blob）不溢位 |
| 窮舉對 BFS oracle（不重置連續串流、SVA 開啟） | 3x3、4x4（含隨機握手）、5x4、1x20、20x1、**5x5（33,554,432 張）**，以及 LABEL_CAP 剛好等於上界的版本：4x4 cap 3、5x4 cap 4、**6x4 cap 4（16,777,216 張）**：**0 mismatch**、不溢位；刻意做小的 4x4 cap 2：會標記 overflow，絕不默默給錯 |
| Volume 對 OpenCV + model（紀錄順序、峰值、ALLOCS、STALL_CYCLES 全比），隨機 TVALID/TREADY | 10,368 張、**1,839,973 個 blob、0 mismatch**；STALL_CYCLES 10,358/10,358 張相等（= 扣除 10 張中止的畸形畫面外的每一張；未比對畫面 0、無法讀取的結果檔 0，兩者都會讓回歸失敗）；含 76,800 與 262,144 個 blob 的畫面（marker 欄位飽和、32 位元 BLOB_COUNT 正確），以及在 W=1024 時存活 label **恰好達到 768** 的上界見證畫面 |
| Concurrent SVA `tb/sva/ccl_sva_rc.sv`（label 生命週期影子模型） | free-list 不變量、只釋放已無人參照的 label、存活＋空閒 == 容量、存活 <= 上界、每個 blob 恰送出一次、串流穩定、stall 有界、H <= MAX_W：所有綁定它的回歸 0 失敗（ccl_top_rc harness：窮舉、volume、隨機、coverage、mutation 的 `sva` 欄；core 單元 TB 與 iCE40 模擬沒有綁定） |
| Formal（abc bmc3，MAX_W=4、LABEL_CAP=3） | BMC PASS：所有 <= 1x3 的畫面到深度 66（涵蓋完整的 label 重用畫面，cover 見證在第 59 步）、所有 <= 2x3 的畫面到深度 100、所有 <= 3x3 的畫面（含 union 與 pending 釋放）到深度 110（最長的 3x3 畫面 101/101/101 在第 103 步送出 marker，所以 512 張 3x3 畫面的畫面結束檢查都有到達；先前的深度 90 漏掉其中 20 張）。這些 PASS 有環境限制：輸入每個 cycle 都有效、沒有背壓、沒有 abort；LABEL_CAP=3 只有在 W=4 時才讓「配置永不被拒」成為緊的檢查，而 W=4（以及所有含背壓／氣泡／abort 的環境）的結果都是 UNKNOWN；cover 皆達成；更大的環境在時間預算內為 UNKNOWN（附深度）——見 [reports/formal_rc.md](reports/formal_rc.md) |
| Mutation（`cca_core_rc` 的 54 個原始碼 mutant，6 個 kill 欄位） | **47 個被殺 + 7 個經論證為等價 = 非等價者 100%**；只有 directed core 測試能殺的 4 個、只有刻意做小的版本能殺的 2 個（[reports/mutation_rc.md](reports/mutation_rc.md)、`reports/kill_matrix_rc.csv`、`mutation/equivalent_rc.md`） |
| 新模組的 code coverage（rc + iCE40） | line **98.89%**，rc 的 SVA cover 全部命中；toggle **87.42%，未達 90% 目標**（584 個未翻轉點中有 459 個是 32 位元 blob／allocation／stall 計數器與 16 位元示範計數器的高位元）；流程以 line >= 98% 與 cover 全中為門檻，toggle 只回報，不再讓 `make rc` 中斷 |

**iCE40 UP5K VGA60 示範**（`rtl/ice40_vga_top.sv`，`make ice40`）：640x480@60 時序的測試圖樣產生器 → 二值化 → 4,096 筆像素 FIFO → rc 核心（640 寬、512 個 label）→ overlay 引擎把上一張畫面的框畫進 1 位元的 SPRAM 畫面緩衝（雙緩衝、顯示時順便清除）。全部使用同一個 25.125 MHz 時脈（P&R 的關鍵路徑在 rc 核心內，29.1–30.0 MHz，兩倍核心時脈不可行）。

| iCE40 結果 | |
|---|---|
| 資源（SG48） | 3,159 LUT4、1,288 FF、29/30 EBR、4/4 SPRAM、1 PLL |
| 時序（nextpnr-ice40，不加 `--timing-allow-fail`） | 需求 25.125 MHz；5 個 seed 為 29.11–29.95 MHz；icetime 29.27 MHz；`make ice40` 會把 bitstream 寫到 `reports/ice40/ice40_vga_top.bin`（不放進版本庫） |
| Verilator，移動圖形，300 個畫面週期 | 301 張：紀錄 == model（順序）且 == OpenCV、STALL_CYCLES == model、每張送入的畫面都有 marker、300/300 張顯示畫面的紅框像素 == 上一張畫面 blob 框的外框、顯示內容 == 二值化圖樣；**即時**：drop／skip／late 皆為 0、每列最多 70 個 stall cycle、穩態像素 FIFO 峰值 45／4,096（週期 1–299；預算：平均每列 <= 160 個 stall cycle）。啟動暫態：週期 0 的 FIFO 峰值 510（reset 後核心花 512 cycle 初始化 free list，而第一張畫面已經開始送入） |
| 什麼會破壞即時性 | 每列工作量 640 + stall 平均必須 <= 800 cycle：8x8 格子上的 4x4 方塊（4,800 個 blob：每列 1,056 cycle）、週期 2 的直條紋（3,520）、間距 2 的點陣（2,084）會讓 FIFO 溢位；該張畫面被中止並標記（`framing_err`），已送出的框仍然正確——RTL 實測與 model 預測一致（reports/ice40_sim.json） |

![iCE40 VGA 畫面](docs/img/ice40_vga_frame.png)

## v2.0：LiDAR range-image 前端
規格：[docs/spec_v2.md](docs/spec_v2.md)。`make v2` 跑完所有 v2 步驟（`make all` 也包含）。

旋轉式 LiDAR 一圈的資料以**轉置**的 AXI4-Stream 視訊送入：一列是一個方位角欄的 32 個 ring（ring 31 帶 TLAST，第 0 欄帶 SOF），
`TDATA = {intensity, range}`，range 單位 2 mm。前端（`rtl/v2/rimg_fe.sv`，v2.1 起 10 級 pipeline：S1–S4、SQ、SC、S5–S8；v2.0 為 9 級）用 Q1.15 的
ring／方位角 ROM 把每個回波轉成 rho／z／x／y，逐欄做地面分割（種子 = 第一個 |z| <= Z_TOL 的有效 ring，之後沿 ring 往上串鏈，
有坡度限制與高度上限），再用下面不需要 atan 的角度判準決定和左（前一個 ring）、上（前一欄）、wrap（最後一欄 <-> 第 0 欄）
鄰居之間的 **link**。新的核心 `rtl/v2/cca_link_core.sv` 沿著 link 做 4-鄰接 union-find，每個 label 累積點數、ring／欄範圍、
x／y／z 範圍與總和，畫面結束時先合併跨越方位角 0/360 度接縫的物件，再把點數 >= N_MIN 的物件以 8 個 32-bit beat 送出，
最後送 footer。debug 串流帶每個像素的 {class, link, 暫時 label} 與 parent table。

以下數字全部量自 RTL 輸出（Verilator，SVA 綁定），輸入來自固定 seed 的 Python LiDAR 模擬器（32 ring、-25..+15 度、
1024 個方位角、雜訊 sigma 2 cm、3 % 掉點、100 m；汽車、行人、桿子、樹、牆，有路緣的斜坡地面；逐像素的地面與物件 ground truth）。

下表是 **v2.0** 當時量到的數字；v2.1 改了流程（見後面幾節），v2.1 乾淨室的數字在「v2.1 證據」表與
[reports/verification_closure.md](reports/verification_closure.md)。

| v2.0 證據 | 結果 |
|---|---|
| 回歸：48 張模擬場景 + 24 stress + 8 overflow + 10 設定 + 4 framing + 15 張「畫面處理中寫暫存器」+ 16 張「畫面處理中 reset」，所有串流隨機 TVALID／TREADY | **118 張受檢畫面，出錯 0 張**：物件與 debug 串流 == bit-exact model；逐像素 class 與 link bit == 獨立 golden（48 張場景，0 px） |
| 分割與物件紀錄 vs 獨立 golden（自己的定點前端 + BFS，不用 union-find，不共用程式碼；RTL 輸出的解碼與 parent table 解析也是 golden 自己的程式） | 由 RTL 傾印的 parent table 解出的分割 == BFS 連通元件；依（最小欄, 最小 ring）排序的紀錄 == golden；15,047 個物件 |
| 畫面處理中的同步 reset（BUG-21 之後新增） | 7 次 reset，分別落在：像素輸入中（早、晚）、最後一個輸入 beat 之後像素還在前端 pipeline 裡、接縫合併（wrap pass）期間、parent table 傾印中、物件紀錄中、footer 中，全部在隨機背壓下；每次 reset 實際落在哪個階段由被放棄畫面的部分輸出檢查；reset 之後的 8 張畫面全部 == model 與 BFS；reset 後 FRAME_COUNT、STATUS 與暫存器預設值正確 |
| 畫面處理中寫暫存器 | 前一張畫面輸入結束後寫、前一張畫面像素還在送時寫（包含切換 DBG_EN、WRAP_EN、link 常數，用跨接縫的車輛場景）、空畫面、跨接縫且每個 ring 都有的 8 欄牆、部分 WSTRB、STATUS W1C；最後的暫存器讀回 == 獨立的暫存器模型 |
| Stress：螺旋、巢狀 U／W、梳子、棋盤、全畫面、跨接縫（含最後一個 ring）、4-hop find、1,023／1,024 個碎片、16,384 碎片棋盤 | 32 種 pattern 通過；overflow 行為（規格第 7 節）在 overflow 畫面上檢查；另外 `ground_tie_h0`（H_SENSOR = 0）與 `regs_all_ones` 也意外溢位，只能以「細分 BFS 分割」加上 bit-exact model 檢查 |
| 不變量 | 14,949 個框都包含其所有點；每張畫面 物件點 + 過濾點 + 丟棄點 == 障礙物像素 |
| Core 窮舉：11 種小幾何的所有合法 {obstacle, link} 畫面，連續不重置，隨機 gap／背壓 | **243,950 張，0 不符**：串流 == model；RTL 分割（debug label 經傾印的 parent table 解出）== BFS 連通元件（8 種不會溢位的幾何），3 種刻意做小的版本則檢查「細分 + 丟棄點數 == footer」 |
| 品質 vs ground truth（50 張測試場景，seed 與調參分開） | 地面 P／R **0.992／0.984**；物件 recall@IoU0.5 **0.888**；過度分割 0.081、合併不足 0.002 |
| Q2.14 link 判準 vs 浮點 atan2 | 212,356 個障礙物點對中 12 個翻轉；50 張中有 2 張物件數差 1 |
| Coverage（v2 RTL） | line 100 %、toggle 93.97 %、29/29 SVA cover 命中、0 個 SVA 失敗 |
| Formal（SymbiYosys BMC，只有 cca_link_core、小參數） | **lk_bmc_2x2 depth 110 PASS**（每張合法 2x2 畫面〔含 left／up／wrap link〕都跑完並檢查；2334 s，預算 4,800 s）；**lk_bmc_2x2_d160 depth 160 PASS**（每張 2x2 畫面連續第二次重複也跑完並檢查，最壞 2 x 77 cycle；3514 s）；**lk_bmc_2x2_nmin depth 82 PASS**（符號化 N_MIN：送出／過濾的物件數與點數 == 依 N_MIN 分的元件大小，每張畫面完整一次；1258 s）；逐週期符號像素 + bubble + 背壓（lk_bmc_pix）到 depth 60 PASS；cover（wrap union、丟棄像素、path compression）全部 REACHED；2,400 s 預算內：3x2 UNKNOWN（未證明；到 step 71 無反例）、2x3 UNKNOWN（未證明；到 step 77 無反例）、ovf UNKNOWN（未證明；到 step 80 無反例）、3x3 UNKNOWN（未證明；到 step 49 無反例）、free UNKNOWN（未證明；到 step 38 無反例）。畫面任務的環境：只有 core（沒有前端）、輸入每個 cycle 有效、無背壓、debug 關、N_MIN = 1（nmin 任務為符號值）、除 lk_bmc_ovf 外不會溢位。**沒有任何 formal property 檢查特徵值或分割本身**（K3 比的是物件數 == 元件數與點數總和）；暫存器、top 與前端不在 formal 模型內。 |
| Mutation（cca_link_core、rimg_fe、rimg_top、rimg_regs 的原始碼 mutant；kill 欄位：core 窮舉、top vs model、top vs 獨立 golden、SVA） | **142 個 mutant（core 87、前端 32、top 9、暫存器 14），殺 138 個，4 個有書面等價分析（m8、m9、m46、m123，[mutation/equivalent_v2.md](mutation/equivalent_v2.md)），非等價者 100 %**；未修改的參考版本（m0）每欄都通過；快取結果只在所有輸入的雜湊相同時才沿用 |
| ECP5 LFE5U-85F-6（yosys + nextpnr，不加 `--timing-allow-fail`） | **83.18／83.80／82.58／81.65／85.34 MHz，5 個 seed 全過 75 MHz gate；100 MHz 未達成**（用同一批 run 的 Fmax 判斷，不另跑 100 MHz P&R）；4,291 LUT4、3,904 FF、17 DP16KD、13 MULT18X18D、0 latch（[reports/v2/ppa.md](reports/v2/ppa.md)）；BUG-21 修正後 seed 3 曾掉到 72.64 MHz（BUG-22），已改寫 core 的丟棄判斷並把 flush 運算元暫存化 |
| xc7z020（yowasp synth_xilinx 估算，未做 P&R） | 3,423 LUT、2,957 FF、8 RAMB36 + 1 RAMB18、13 DSP48；Vivado TCL 尚未執行，需在 Vivado 主機上跑 |

![RTL 在 range image 上的分群](docs/img/v2_range_clusters.png)
![俯視圖與 RTL 3D 框](docs/img/v2_bev.png)

### 不用 atan 的 link 判準
Bogoslavskyi & Stachniss 用「射向較遠點的光束」與「兩點連線」之間的夾角 beta 判斷相鄰兩個回波是否屬於同一物件。
令 d1 = max(r1, r2)、d2 = min(r1, r2)、psi 為兩光束夾角：beta = atan2(d2 sin psi, d1 - d2 cos psi)，link <=> beta > theta。
0 < psi < 90 度且 d1 >= d2 > 0 時第二個引數為正，beta 落在 (0, 90 度)，tan 在此嚴格遞增，所以
beta > theta <=> min(r1, r2) * A > max(r1, r2) * B，A = sin psi + tan theta cos psi，B = tan theta。
硬體每個方向只要兩個乘法器和一個比較器，不用除法、不用 atan。A、B 是 Q2.14 的 AXI4-Lite 暫存器；唯一的誤差來自 A、B
捨入到 14 位小數：212,356 個障礙物點對中有 12 個翻轉，全部是「浮點會連、定點不連」。

**上／wrap 鄰居的 psi：v2.1 起每個 ring 用精確值。** 同一 ring 相鄰兩欄光束的真實夾角是
arccos(cos^2(el) cos(d_az) + sin^2(el)) ~= d_az cos(el)，在 -25 度的 ring 比方位角步距小 9.4 %。v2.0 對每個 ring 都用
方位角步距（單一 A_UP）；v2.1 加了 32 筆的 case ROM `rimg_aup_rom`（每個 ring 一個 A，theta = 10 度），由 CTRL.UP_RING
選擇（reset 為 1；設 0 回到 v2.0 行為）。獨立的 BFS golden 用兩條光束方向向量的內積自己算每個 ring 的常數。
`scripts/v2_psi_check.py`（50 張測試場景 500..549 的上方與 wrap 障礙物點對，共 115,010 對）：步距近似與精確夾角相比有 23 個
浮點判斷不同，其中包含 v2.0 提到的場景 500..509 的 2 對（場景 508，第 6 欄 ring 18、第 515 欄 ring 6）；這些點對上定點對
精確浮點的翻轉由 **單一 A_UP（v2.0）21 個 → 每 ring ROM（v2.1）6 個**，剩下 6 個是 Q2.14 捨入，與 left 方向的翻轉同類。
以上是項目 3 的 commit（尚無路緣處理）量到的。在最終 v2.1 程式（路緣處理開啟，部分路緣像素從障礙物變成地面；BUG-25 之後
reset 值為 75／400／75）上同一檢查有 105,473 個上方／wrap 障礙物點對：步距 vs 精確 22 個，定點 vs 精確 20（單一 A_UP）→ 6（每 ring ROM）；前述 2 對中只剩
場景 508 第 6 欄 ring 18 仍是障礙物點對（reports/v2/psi_check.json）。

### v2.1 對 range-image 流程的修改（合併後的程式重跑所有 v2 gate）
* **上／wrap link 每個 ring 用精確 psi**（見上）。
* **地面鏈的路緣處理**（`KERB_H` 0x40、`KERB_DRHO` 0x44、`KERB_DRHO_MIN` 0x48；單位 2 mm，reset 值 75／400／75 =
  0.15 m／0.8 m／0.15 m；`KERB_DRHO` = 0 關閉）。某 ring 的回波比上一個地面點遠 KERB_DRHO_MIN..KERB_DRHO、高度差不超過
  KERB_H、低於 Z_MAX，且不是緊接在另一個路緣台階之後，就以新的基準繼續地面鏈。先做 bit-exact 模型，再做獨立 BFS golden
  （自己的程式），最後 RTL（對兩者 0 不符）。三個值的評估只用 dev seed 1000..1019，規則在掃描前就固定（在地面 P >= 0.992、
  R >= 0.984、物件 recall 不低於無路緣時的條件下，最大化 cluster precision；reports/v2/tune_kerb.json）。
  **審查找到兩個問題（BUG-25）：**(1) v2.1 原本的 75／250／50 是四捨五入後才過 0.992 下限（dev P = 0.991983）；用精確比例
  套同一條規則選出 75／400／75（dev P 0.992182），已改成 reset 值；(2) 0.992／0.984 這兩個下限是 v2.0 在測試 seed 上量到的
  地面 P／R，所以測試集資訊進了規則的門檻（參數評估本身只用 dev）。
  測試場景 500..549（seed 與 dev 分開），RTL：

  | 指標 | v2.0（無路緣） | v2.1（路緣 75／400／75） |
  |---|---|---|
  | 地面 precision | 0.9920 | **0.9909** |
  | 地面 recall | 0.9841 | 0.9945 |
  | 物件 recall @ IoU 0.5 | 0.8879 | 0.8904 |
  | cluster precision @ IoU 0.5 | 0.5272 | 0.6985 |
  | 過度分割 | 0.0806 | 0.0806 |
  | 合併不足 | 0.0015 | 0.0020 |
  | 沒對上、且多半是地面的 cluster（在路緣） | 477（458） | 151（132） |

  （撤回的 75／250／50 在測試 seed 上是 0.9906／0.9953／0.8904／0.7140。）
  **地面 precision 低於 0.992 的下限（0.9909）**：規則在 dev seed 上成立（P 0.99218），在測試 seed 上不成立（誤判為地面的像素
  7,045 → 8,031，漏掉的地面 14,016 → 4,811）。調參時多出來的誤判地面來自物體側面（車身）最低的回波，看起來像路緣台階；
  測試 seed 上的殘差沒有再深入分析。這是實際的取捨，照實回報，沒有用測試 seed 重新調參。KERB_DRHO = 0 可關閉路緣規則
  （回歸測試有跑這個設定，對模型與 BFS）。
* **時序（100 MHz 嘗試，兩輪）**：第一輪在前端加一級 SC，提前一個 cycle 對舊、新兩個地面基準都算好坡度／路緣判斷（迴路只剩
  2 選 1）；第二輪把 core 的 run 累加移到 accept 之後一個 cycle。行為與 cycle 數不變（前端延遲多 1 cycle，模型與 BFS
  看不到）。ECP5 seed 1／2：84.45／84.03（項目 3 + 2）→ 85.98／84.25（第一輪）→ 88.07／82.67 MHz（第二輪）。最終 5 個 seed
  **88.07／82.67／89.26／82.77／86.65 MHz：75 MHz 門檻 PASS，100 MHz 未達成。** 剩下的關鍵路徑是 S_UN4／S_FL3 的特徵表合併
  寫入資料（u_loq／flush 運算元 → ft_merge 加法與比較 → FT 寫入資料）；要切開必須讓每次 union 與 flush 多 1 cycle，超出兩輪的範圍。

| v2.1 證據（合併後最終程式） | 結果 |
|---|---|
| Lint | verilator -Wall 乾淨（rimg_top、cca_link_core 3x2） |
| 回歸（含 kerb_off、kerb_wide、up_ring_off、暫存器極值、路緣邊界畫面、UP_RING／KERB_* 中途寫入、所有暫存器讀回含 reset 值） | **126 張受檢畫面，出錯 0 張**；48 張場景的逐像素 class 與 link bit == 獨立 golden（0 px）；15,150 個物件（BUG-25 後重跑） |
| Core 窮舉（11 種幾何） | 243,950 張，0 不符 |
| Coverage | line 100 %、toggle 94.17 %、所有 SVA cover 命中 |
| Q2.14 link 對浮點 atan2 的翻轉（測試場景） | 障礙物點對 left 2、up 6、wrap 0；1 張畫面物件數差 1 |
| ECP5 LFE5U-85F-6 | 4,324 LUT4、4,428 FF、17 DP16KD、13 MULT18X18D、0 latch；88.07／82.67／89.26／82.77／86.65 MHz |
| xc7z020 估算（只有合成） | 3,630 LUT、3,228 FF、8 RAMB36 + 1 RAMB18、13 DSP48 |
| Mutation（177 個，含 35 個 v2.1 新 mutant） | **殺 170 個，7 個書面等價（m8、m9、m46、m123、m162、m166、m169），非等價 100 %**。在最終 RTL 上第一次只有 90.8 %（16 個存活，都是 v2.1 的測試缺口），補了路緣邊界畫面、UP_RING／KERB_* 中途寫入、reset 組最後跑在 reset 值上（也加進回歸）；BUG-25 改了 reset 值後全部重跑，結果相同 |
| Formal（項目 1 改了 cca_link_core，全部重跑） | lk_bmc_2x2 PASS（1,504 s）、lk_bmc_2x2_d160 PASS（4,524 s）、lk_bmc_2x2_nmin PASS、lk_bmc_pix PASS；cover wrap／drop／compress REACHED；3x2（depth 69）、2x3（78）、ovf（82）、free（39）、3x3（49）UNKNOWN，未證明（各 2,400 s 預算） |

### Overflow
碎片超過 MAX_LABELS-1（1,023）時，需要新 label 的像素會被丟棄（label 0、沒有特徵、不能透過它連接），畫面照常完成，
footer 記錄丟棄的像素數並設定 overflow 位元（STATUS 中的 sticky 位元）。已標記像素的分割是真實分割的細分（對 BFS 檢查），
點數守恆包含丟棄點，下一張畫面完全正確。

### v2.0 的限制
* 只有模擬資料。SemanticKITTI 與 depth_clustering 的比較（`scripts/vivado_host/semantickitti_compare.py`）以及 Vivado xc7z020
  實作（`scripts/vivado/impl_v2_xc7z020.tcl`）**尚未執行，需在 Vivado 主機上跑**。版本庫不含任何 SemanticKITTI 資料；
  腳本不會下載任何東西，資料集需由使用者自行準備（見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。
* IoU 0.5 的 cluster precision 只有 0.53：沒對上的 cluster 多半是路緣附近被判成障礙物的地面點（地面模型沒有處理路緣）。（v2.1 加了路緣處理：0.6985，代價是地面 precision 0.9909 < 0.992，見上。）
* 地面分割是逐欄的鏈，沒有跨欄平滑。
* 一次只處理一張畫面（下一張的 SOF 要等 footer）；最壞情況的 find 深度不是小常數（和 v1 相同）。
* Formal 只涵蓋 core、小參數、BMC：完整畫面只有 2x2 證到（含連續第二次重複，以及一次重複的符號化 N_MIN）；3x2 以上的畫面任務在 40 分鐘內為 UNKNOWN（未證明）。環境：無背壓、debug 關、N_MIN = 1、除 lk_bmc_ovf 外不溢位；沒有 formal property 檢查特徵值或分割本身；前端、暫存器與 top 只靠模擬（對兩個獨立參考）驗證。
* 100 MHz 未達成；剩下的關鍵路徑是 core 的逐像素 accept 判斷（line-buffer label -> cache 比較 -> accept）。（v2.1 兩輪 pipeline 後：最佳 seed 89.26 MHz，仍未達 100 MHz；關鍵路徑變成 union／flush 的特徵表合併寫入。）
* 計數器與總和不會飽和，而是回繞或截斷；在支援的尺寸內不會發生：x／y／z 總和（s32 cm）到 64 x 2048 都放得下，128 x 2048
  可能溢位（規格 1.1 節）。

## v2.1：每時脈 2 像素的 run-length 前端
規格：[docs/spec_rle.md](docs/spec_rle.md)。`make rle` 跑全部步驟（也包含在 `make all` 裡）。

`rtl/rle/rle_top.sv` 吃 16-bit AXI4-Stream（每拍兩個 8-bit 像素，一列 ceil(W/2) 拍；奇數寬度時每列最後一拍的高位像素
是填充值，硬體會忽略），兩個像素都照 v1 的方式二值化，轉成 run（`rle_runs`，每拍最多一筆 FIFO 項目），存進 512 筆的
FIFO，再由從 v1 core 改出來的 union-find 標記器（`cca_rle_core`）以 **run** 為單位標記：merger table、特徵字、
union／flush／find 微操作都相同，EOF 掃描器直接用**沒改過的** v1 `eof_scanner`。輸出紀錄、marker、順序與暫存器表
都跟 v1 一樣；差別：不支援形態學（MORPH_EN 讀回 0）、VERSION 0x524C4532、LABELS_USED 計的是 run 的 label 數（不會比
v1 多）、STALL_CYCLES 是標記器的工作 cycle 數。v1 的檔案一個都沒改。

為什麼用 v1 core 而不是 label 回收版：v1 的 MT／FT／掃描器不用新增輸出邏輯就能得到完全相同的紀錄串流與順序
（blob 的 root 就是它在掃描順序中第一個 run 的 label，跟 v1 一樣）；run 標記器配置的 label 不會比 v1 多，所以 4,095
個 label 的容量涵蓋 v1 能處理的所有畫面；rc 版的列尾輸出與 free list 要針對 run 重新推導、重新證明，對吞吐量沒有幫助。

| v2.1 RLE 證據 | 結果 |
|---|---|
| 模型 == OpenCV（`scripts/rle_gate.py`） | 400 張（195 張奇數寬度）、51,774 個 blob，0 不符；400 張的輸出順序都 == v1 模型；labels_used == run label 數；run label 62,031 個 vs v1 label 66,984 個 |
| 窮舉，連續不重置、SVA 開，對 C++ BFS | 15 組掃描（reports/rle/exhaustive.json），0 不符：3x3、3x5、4x4、5x4、7x3、6x4（16,777,216）、8x3（16,777,216）、5x5（33,554,432）、1x20、20x1 的所有畫面；含奇數寬度 3/5/7；4x4 另加隨機間隙＋背壓；4x4／5x4／6x4 用 4 筆 run FIFO（4x4、6x4 加間隙＋背壓）；4x4 只給 4 個標籤（溢位路徑） |
| Volume 對 OpenCV + 模型，隨機 TVALID／TREADY | 10,674 張（v1 volume 組不含形態學、300 張奇數寬度、run 容量 4,095／4,096 畫面、格式錯誤畫面），917,404 個 blob，對 OpenCV 與模型（順序、labels_used、overflow、10,659 張的 STALL_CYCLES）皆 0 不符；0 張未比對 |
| 吞吐量（每張格式正確的 volume 畫面連續送） | 10,654 張，每張的輸入停頓 cycle 與 accept 區間 == cycle 模型；**6,102 張沒有任何停頓**（每時脈一拍 = 2 px/clk；其中 147 張奇數寬度畫面是 W / ceil(W/2) px/clk）（gray64 1,000 張、PCB 100 張、格式錯誤後的 20 張全數）；整體 115 M 像素 0.797 px/clk，被密集的合成畫面拉低（64x64 隨機 9,000 張 1.02 px/clk、VGA 形狀畫面 200 張〔含椒鹽、格點、梳子〕0.66 px/clk、奇數寬度 300 張 0.65 px/clk；最差單張：300 層深鏈 0.50 px/clk）；逐張表 reports/rle/throughput.csv |
| 畫面處理中 reset | 641 次 reset（product 版、連續串流、縮小版），之後 598 張全部 == BFS，暫存器預設值正確 |
| SVA／覆蓋率 | SVA 0 失敗；所有 rle cover 命中；line 原始 **98.36 %**（ft_merge 中 2 個 area == 0 分支不可達，由 a_merge_nz_un／a_merge_nz_fl 斷言，豁免後 100 %），toggle 92.55 %；定向階梯畫面產生 4..11 hop 的 find |
| Formal（SymbiYosys BMC，rle_runs → run FIFO → cca_rle_core + scanner，MAX_W 4） | **rle_bmc_4x3、rle_bmc_3x3（奇數寬度）、rle_bmc_ovf（MAX_LABELS 4）PASS**：該尺寸所有影像、一張完整畫面，blob 數 == 8-連通元件數，面積／總和檢查；cover union／overflow／FIFO 滿停頓 REACHED；4x4（depth 58／115）、兩張連續 4x2（94／120）、free 環境（38／80）UNKNOWN，未證明 |
| Mutation（rtl/rle/ 的 80 個原始碼 mutant；欄位：窮舉、隨機、模型〔含 STALL_CYCLES 與 cycle 模型〕、SVA） | **殺 76 個，4 個有書面等價分析（m15、m34、m65、m80，[mutation/equivalent_rle.md](mutation/equivalent_rle.md)），非等價者 100 %** |
| ECP5 LFE5U-85F-6 | 2,587 LUT4、1,242 FF、35 DP16KD、0 DSP；75 MHz 門檻 5 個 seed 皆 PASS，Fmax 77.23／80.65／81.41／80.24／80.95 MHz（未使用 --timing-allow-fail）；100 MHz 未達成（關鍵路徑：run 面積 → FT 合併寫入） |

## 執行
前置需求：Ubuntu 24.04（下方結果是在 4 vCPU／15 GB 的機器上產生）、GNU make，以及 `make setup` 時需要網路（它會從 PyPI
把 Python 套件 pip install 到 `.venv/`，並從 github.com/YosysHQ/sby 把 SymbiYosys 的 `yosys-0.33` tag clone 到 `tools/`）。
```bash
sudo apt-get install -y yosys iverilog verilator nextpnr-ecp5 fpga-trellis nextpnr-ice40 fpga-icestorm z3 git make g++ python3-venv zip
make setup && make all     # v1、label 回收 + iCE40、v2 range image、RLE 全部（v2.1 乾淨室在 4 vCPU 上 10 小時 34 分）
make rc                    # 只跑 label 回收版本與 iCE40 VGA 示範
make v2                    # 只跑 v2 LiDAR range-image 前端（docs/spec_v2.md）
make rle                   # 只跑每時脈 2 像素的 run-length 版本（docs/spec_rle.md）
make quick                 # 約 10 分鐘的快速子集（只有 v1）
```
可調參數：`EXH_BIG=5x5|6x4|none`、`SKIP_PNR=1`、`SKIP_MUT=1`、`SKIP_FORMAL=1`、`SKIP_PYUVM=1`。`make all` 最後執行
`scripts/summarize.py`，產生 `reports/verification_closure.md`；這次沒有重新產生的報表會被標成 STALE（FAIL）。
bitstream、P&R 工作目錄、波形與 `build/` 不放進版本庫（見 `.gitignore`）。

### 工具版本
乾淨室重跑時 `scripts/versions.sh` 記錄的版本（`reports/versions.txt`）；fpga-icestorm 是在同一台機器上用 `dpkg -s` 查的。
其他版本可能也能用，但沒有測過。

| 工具 | 版本 |
|---|---|
| OS | Ubuntu 24.04.5 LTS，4 vCPU |
| Verilator | 5.020 2024-01-01（Debian 5.020-1） |
| Yosys | 0.33（git sha1 2584903a060） |
| SymbiYosys（sby） | tag `yosys-0.33`（85dd50b），z3 4.8.12 |
| nextpnr-ecp5／nextpnr-ice40 | 0.6-3build5；ecppack（fpga-trellis）1.4-2build4；fpga-icestorm 0~20230218gitd20a5e9-1 |
| Icarus Verilog | 12.0（stable） |
| g++ | 13.3.0（Ubuntu 13.3.0-6ubuntu2~24.04.1） |
| Python（venv） | 3.13.18 |
| OpenCV（cv2） | 5.1.0（opencv-python-headless 5.1.0.95） |
| numpy／scikit-image／matplotlib／imageio | 2.5.5／0.26.0／3.11.2／2.38.2 |
| cocotb／pyuvm／cocotb-coverage | 2.1.0／5.0.0／2.0 |
| yowasp-yosys（只用於 xc7z020 估算） | 0.71 |

### 乾淨室結果（v2.1）
把 v2.1 的檔案解到空目錄，從零跑 `make all`（venv 與 SymbiYosys 由 `make setup` 建立）：2026-12-21 07:54 到 18:28 UTC
（10 小時 34 分，4 vCPU），exit code 0。總表（`scripts/summarize.py`）共 **85 列：84 PASS、0 FAIL、1 NOT MET**，所有報表都是
這次重跑產生（stale: none）。版本庫裡的 `reports/` 就是這次重跑的文字報表；完整總表見
[reports/verification_closure.md](reports/verification_closure.md)。牆鐘時間與「結果為 UNKNOWN 的 formal 任務跑到的深度」
會隨機器負載變動，每次略有不同；本 README 內文的數字除非註明「乾淨室」，否則來自開發時的執行。

| 範圍 | 列數 | PASS | FAIL | NOT MET |
|---|---|---|---|---|
| v1 核心（gates、窮舉、volume、pyuvm、SVA、coverage、formal、mutation、PPA、PCB AOI、lint）＋「所有報表皆為本次產生」檢查 | 24 | 24 | 0 | 0 |
| label 回收核心（`rc:` 開頭的列） | 20 | 19 | 0 | 1 |
| iCE40 UP5K VGA 示範（P&R＋模擬） | 2 | 2 | 0 | 0 |
| v2 LiDAR range-image 流程（`v2:` 開頭的列） | 14 | 14 | 0 | 0 |
| 每時脈 2 像素 run-length 版本（`rle:` 開頭的列） | 25 | 25 | 0 | 0 |
| **合計** | **85** | **84** | **0** | **1** |

唯一的 NOT MET 列（原文照錄）：

| Criterion | Measured | Status |
|---|---|---|
| rc: new modules toggle >= 90 % | toggle 87.42 %; 459 of the unhit points are bits of over-wide status counters (excluding them 97.01 %, informational) | NOT MET |

有些 PASS 是依「有界」的條件判定：v1 的 Formal 列是 BMC PASS（`abc pdr` 證明在預算內為 UNKNOWN）；rc、v2、RLE 的 formal
列只要求小畫面的 BMC PASS（更大的任務為 UNKNOWN，未證明）；v2／RLE 的 toggle 列是「只回報、不擋流程」。詳見 `reports/`
下各部分的 formal 報表。

## Vivado 主機後續（尚未執行，需在 Vivado 主機上跑）
* `scripts/vivado/impl_v2_xc7z020.tcl`：v2 range-image 版本的 xc7z020 實作。
* `scripts/vivado_host/semantickitti_compare.py`：SemanticKITTI 掃描 → 64x2048 range image → Verilator → 與 depth_clustering 比較（資料需自備）。
* `scripts/vivado/impl_xc7z020.tcl`：xc7z020clg400-1、150 MHz out-of-context synth/place/route 與 utilization/timing/power 報告。
* `scripts/vivado/xsim_sva.tcl`：在 xsim 跑 concurrent SVA 與 SV-UVM replay 環境。
* 把 pcb-aoi 的 difference mask 餵進 Verilator model，確認瑕疵框與 Python pipeline 一致。

## 誠實的限制
* **從未在實體板子上跑過。** 所有 FPGA 結果（ECP5 與 iCE40，所有版本）都只有合成、P&R 與模擬，沒有任何 bitstream 載入過硬體。
* **沒有執行：Vivado 流程與 SemanticKITTI 比對。** `scripts/vivado/*.tcl`（xc7z020 實作、xsim SV-UVM／SVA）與
  `scripts/vivado_host/semantickitti_compare.py`（SemanticKITTI vs depth_clustering）從未執行過；xc7z020 數字是 yowasp-yosys
  的合成估算。所有 LiDAR 結果都來自專案自己的模擬器（`golden/lidar_sim.py`），不是真實掃描。
* **label 回收模組的 toggle coverage 未達標（NOT MET）**：87.42 %，目標 90 %（乾淨室總表中唯一不是 PASS 的列）。
* **沒有達到 100 MHz**：所有 ECP5 版本都沒有（v1 79.7–85.5 MHz、v2.1 range image 82.67–89.26 MHz、RLE 77.23–81.41 MHz，
  各 5 個 seed；75 MHz gate 全部通過）。iCE40 示範只用一個 25.125 MHz 時脈。
* pyuvm 不是 SystemVerilog UVM，而是用 Python 實作的 UVM 方法論（沒有 SV constraint solver）。
* v1 沒有 label 回收：每張畫面最多 4,095 個 label，超過時標記 overflow、不輸出 blob（絕不默默給錯）；label 回收版本見上方 stretch 一節。
* find 深度沒有小常數上界：特製的階梯形可達 k−1（已驗到 299），對抗性輸入下最差吞吐量可降約 100 倍（STALL_CYCLES 會精確回報）。
* 一次只處理一張畫面；ECP5 未達 100 MHz；RO 狀態暫存器在 marker 進入 FIFO 時更新（可能比 m_axis 送出早約 4 cycle）。
* Formal 只在 6 寬小參數版本上跑；前端（frame_guard、morph、AXI-Lite）只有模擬驗證；mutation 只針對 cca_core 與 eof_scanner。
* label 回收版本：formal 只對很小的畫面做 BMC（<= 1x3、<= 2x3、<= 3x3 的畫面，且只在輸入每個 cycle 有效、無背壓、無 abort 的環境下；4x3 與自由環境在 30 分鐘內停在深度 63／45〔v2.1 乾淨室〕，結果為 UNKNOWN）；對所有 W 的上界依靠紙上引理加上機器驗證的最大值計算，不是對 RTL 的形式證明。每列 stall 沒有小常數上界，即時性取決於輸入影像。
* **iCE40 示範只有模擬與 P&R，沒有上板實測**（手邊沒有硬體）；「overlay 來不及畫完」的路徑只能透過 `dbg_hold` 測試掛鉤觸發。

## 參考文獻
Rosenfeld & Pfaltz 1966；Bailey & Johnston 2007；Klaiber et al.；LinkRunCCA（OpenCores）；UVM 1.2；pyuvm；OpenCV。

## 授權
MIT，Copyright (c) 2026 the author。流程用到的第三方工具、套件與範例資料（都沒有放進版本庫，也不含任何資料集）：
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
