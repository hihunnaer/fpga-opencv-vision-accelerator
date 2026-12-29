# 導覽：dToF 光子到深度 RTL 引擎

這份文件寫給第一次打開本專案的讀者，依序說明：要解決的問題、資料流、如何執行、每個檔案在做什麼、
如何閱讀報告，以及 RTL 從哪裡開始讀。文中數字皆取自 `reports/`，並標註來源。規範性的定義以
`docs/spec.md` 為準；設計理由見 `docs/design-decisions.md`；
完整錯誤紀錄見 `docs/bug_log.md`。

---

## 1. dToF 要解決什麼問題

直接飛時測距（direct Time-of-Flight, dToF）LiDAR 發射短雷射脈衝，以 SPAD（單光子雪崩二極體）偵測
返回的光子，再用 TDC（時間數位轉換器）記錄光子相對於發射時刻的到達時間。距離 = 光速 × 飛行時間 / 2。

困難在於單一光子的訊息量極少：

* 每次發射（shot）通常只收到 0 或 1 個光子，其中很多是環境光（背景）而不是回波。
* 所以要對同一個像素重複發射數百到數千次，把每個光子的到達時間累積成一個直方圖（TCSPC：
  time-correlated single photon counting）。回波會在直方圖上形成一個峰，背景則大致是平的底。
* 從直方圖找出峰的位置（並內插到比 bin 更細的精度），換算成毫米，再判斷這個峰是否可信。

本專案的 RTL 就是做這件事的硬體：每個時脈吃進一個光子事件，每個像素輸出一個 32 位元深度字。
預設參數下一個 bin = 250 ps = 37.5 mm（c = 3.0e8 m/s 的慣例，見 `docs/design-decisions.md` §5），
最多 1024 個 bin，涵蓋約 38 m。

---

## 2. 資料流

```
                AXI4-Lite (暫存器：W/H/LOG2B/TAPS/T_DET/MM/OFFSET/CONF_SHIFT/DBG_PIXEL、計數器)
                                   │
                                   ▼
                         ┌───────────────────┐
                         │    axil_regs      │  staging / active 影子暫存器，SOF 被接受時載入
                         └─────────┬─────────┘
                                   │ 每像素組態 (cfg)
 s_axis_evt (16 bit)               ▼
 {has_photon, tdc[9:0]}  ┌───────────────────┐
 TUSER=SOF, TLAST=像素結束 │  dtof_top 前端     │  bin = tdc >> (10-L)；像素/frame/欄位計數
 ───────────────────────▶│                   │
                         └─────────┬─────────┘
                                   ▼
                ┌──────────────────────────────────────────┐
                │ hist_unit：ping-pong 直方圖                │
                │  active bank: S0 讀 → S1 RAM 資料 → S2 +1 │  1 photon/clk，W1/W2 轉送 (H1–H4)
                │  idle bank  : 逐 bin 掃描讀出 + 清除寫入   │  H5–H7 控制切換與掃描
                └──────────────────┬───────────────────────┘
                                   │ 掃描串流：1 bin/clk，bin 0..B-1，附 PC、L、cfg
                                   ▼
                ┌──────────────────────────────────────────┐
                │ peak_unit                                 │
                │  7-tap 匹配濾波器 y[i]（5 級管線）          │
                │  argmax（第一個嚴格最大值）→ k, y0, ym1, yp1 │
                │  背景 bg = (PC>>L)·Σh ；diff = y0 - bg      │
                │  valid = diff > T_DET ；conf = min(diff>>CS,255)
                │  frac_div：frac = 256(ym1-yp1)/(2(ym1-2y0+yp1))，±128
                │  depth = ((k·256+frac)·MM >> 16) + OFF，箝制 0..65535
                └───────────┬───────────────────┬──────────┘
                            ▼                   ▼
         m_axis_depth (32 bit)                m_axis_hist (16 bit，除錯)
         {valid, 7'b0, conf[7:0], depth_mm}   DBG_PIXEL 指定像素的完整直方圖
```

重點：

1. **直方圖（`rtl/hist_unit.sv`）。** 每個光子對一個 bin 做讀–改–寫（RMW）。區塊記憶體讀取有
   延遲，寫入在讀取後 2 個時脈才送出，所以連續落在同一 bin 的光子需要轉送（forwarding）。兩個 bank
   輪流：一個累積目前像素，另一個被掃描並清除。危障表 H1–H7 見 `docs/spec.md` §5。
2. **匹配濾波（`rtl/peak_unit.sv`）。** 係數 {255, 155, 35, 3}（σ = 1 bin 的取樣高斯，
   `sim/params.yaml`），對稱 7-tap，邊界補零。
3. **峰值與偵測。** 取第一個最大值 k；背景以整數 `PC >> L` 估計（B = 1024 時光子少於 1024 個就是 0，
   見 `docs/design-decisions.md` §5）。T_DET 由主機設定（`reports/host_policy.md`）。
4. **次 bin 內插（`rtl/frac_div.sv`）。** 拋物線頂點，用 1 + 7 個時脈的循序恢復式除法器；每像素
   只做一次，延遲被下一個像素的掃描隱藏。
5. **輸出。** 每個輸入像素恰好一個深度字，順序相同；TUSER 標示 frame 首像素，TLAST 標示行尾。

時序：輸入每個時脈一個 beat（量測吞吐 1.000000，`reports/bitexact.md`）；掃描每個時脈一個 bin，所以
像素週期至少 B + 4 個時脈（`reports/pixel_rate.md`；L = 10 時量測中位數 1027、最差 1028 個時脈，
`reports/bitexact.md`）。若某像素的 beat 數多於 B + 4，週期就由輸入決定，即 max(B + 4, 每像素 beat 數)。

---

## 3. 如何執行

### 3.1 需求

`Makefile` 的 `versions` 目標會記錄所用工具：Yosys、Icarus Verilog、Verilator、nextpnr-ecp5、
nextpnr-ice40、z3、Python。程式碼規範（`docs/coding-rules.md`）以 Yosys 0.33、Icarus 12.0、
Verilator 5.020 為準。Python 套件（numpy、scipy、matplotlib、pyyaml、imageio、cocotb 2.1.0、
cocotb-test）由 `make venv` 安裝到 `.venv/`。第一次跑 formal 時，`tools/sby` 若不存在會從 GitHub
clone SymbiYosys（`yosys-0.33` 分支）並安裝。

### 3.2 一鍵執行

```bash
./run_all.sh          # = make clean && make all
make all              # versions lint data golden_selftest cocotb verilator formal pnr quality summary
```

`make all` 依序執行下列目標，任何一步失敗就停止（`docs/coding-rules.md` 第 7 條）：

| 目標 | 實際做什麼（定義於） | 產出 |
|---|---|---|
| `versions` | 記錄工具版本（`Makefile`） | `reports/versions.txt` |
| `lint` | 所有 RTL 頂層各跑 `verilator --lint-only -Wall`（含/不含 `SIM_ASSERT`），加上 Yosys `synth -top dtof_top` 與 `pnr_wrapper` 檢查（`mk/lint.mk`） | `reports/json/lint.json` |
| `data` | `scripts/gen_cases.py` 產生全部模擬測資與黃金期望值（`mk/data.mk`）；會先 `rm -rf build/data` | `build/data/`、`reports/json/data.json` |
| `golden_selftest` | 黃金模型自我測試（`scripts/golden_selftest.py`） | `reports/golden_selftest.md` |
| `cocotb` | = `cocotb_hist`（`mk/hist.mk`）+ `cocotb_top`（`mk/top.mk`），Icarus + cocotb | `reports/json/hist_cocotb.json`、`reports/json/top_cocotb.json`、`reports/*_cocotb.log` |
| `verilator` | = `verilator_regress`（逐位元組比對回歸）+ `verilator_cov`（覆蓋率）（`mk/top.mk`） | `reports/bitexact.md`、`reports/coverage/` |
| `formal` | = `formal_hist`：SymbiYosys 證明 `formal/hist_conservation.sby`（`mk/hist.mk`） | `reports/json/formal.json`、`reports/formal_hist.log` |
| `pnr` | `synth_hist`（hist_unit 單獨合成）+ `scripts/pnr.py`（ECP5 / UP5K 布局繞線與打包） | `reports/hist_synth.md`、`reports/ppa_ecp5.md`、`reports/ppa_up5k.md`、`reports/pixel_rate.md`、`reports/pnr_logs/` |
| `quality` | `scripts/quality.py`：先確認 RTL 輸出與黃金相同，再算深度品質並檢查凍結門檻（`mk/quality.mk`） | `reports/quality.md`、`docs/img/*` |
| `summary` | `scripts/summary.py`：把 `reports/json/*.json` 合併成逐條驗收標準 | `reports/summary.json` |

注意：

* `verilator` 需要先有 `build/data`（`data` 目標）；`quality` 需要 `verilator` 產生的 `*.s0.out`。
* 不要在回歸執行時另外跑 `make data`：它會刪掉 `build/data`，曾造成 404 個 harness 失敗
  （`docs/bug_log.md` B09）。
* 串流協定的形式驗證（`formal/dtof_streams_fv.sv`）正在加入中，其 make 目標名稱請以 `Makefile` 與
  `mk/*.mk` 為準。

### 3.3 不在 `make all` 內的目標

| 目標 | 用途 |
|---|---|
| `make directed` | 只產生 directed 邊界案例（`scripts/directed_cases.py`），`verilator_regress` 會自動呼叫 |
| `make verilator_trace` | 建置可輸出波形的 harness（`build/verilator/obj_trace/harness`） |
| `make verilator_mutation` | 頂層 20 個 RTL 突變（`tb/verilator/mutate.py`）→ `reports/json/mutation_top.json` |
| `make mutants_hist` | hist_unit 的 cocotb 突變（`tb/cocotb/hist/mutants.sh`） |
| `make cocotb_hist` / `make cocotb_top` / `make formal_hist` / `make synth_hist` | 單獨執行 `make all` 中的子步驟 |
| `make clean` | 刪除 `build/` |

### 3.4 大約需要多久

各報告記錄的時間：產生測資 12.6 s（`reports/json/data.json`）、黃金自我測試 44.3 s
（`reports/golden_selftest.md`）、hist_unit cocotb 51.4 s（`reports/json/hist_cocotb.json`）、頂層 cocotb
1.9 s（`reports/json/top_cocotb.json`）、Verilator 回歸 158 s（4 個 worker，`reports/bitexact.md`）。
形式驗證最慢：bmc 360.8 s、cover 346.8 s，abc pdr 的 `prove` 任務會跑到 600 s 上限
（`reports/json/formal.json`）。

---

## 4. 檔案地圖

| 路徑 | 內容 |
|---|---|
| `docs/spec.md` | **規範**：暫存器表、串流格式、每像素整數管線（§4）、hist_unit 危障表（§5）、位元寬度（§6）、檔案格式（§8） |
| `docs/design-decisions.md` | 設計取捨：RMW 轉送、ping-pong、B 與像素速率、除法器、背景估計與 pile-up、光速慣例 |
| `docs/coding-rules.md` | RTL 與 Python 的撰寫規則（Yosys/Icarus/Verilator 都能接受的 SV 子集、記憶體一讀一寫、只用 int64） |
| `docs/bug_log.md` | 合併的錯誤紀錄（B01–B18）、突變證據、流程教訓；原始紀錄在 `docs/bug_log_top.md`、`docs/bug_log_hist.md` |
| `docs/img/` | `make quality` 產生的圖（深度圖、除錯直方圖、MAE vs SBR、pile-up、std vs CRLB、深度隨 shot 數浮現的 GIF） |
| `rtl/dtof_top.sv` | 頂層：分 bin、像素/frame/欄位追蹤、每像素 cfg 打包，連接下列模組 |
| `rtl/hist_unit.sv` | ping-pong 直方圖、RMW 管線與轉送、掃描與清除、背壓 |
| `rtl/peak_unit.sv` | 匹配濾波器、argmax、背景、偵測、信心值、深度換算、輸出 FIFO、除錯直方圖輸出 |
| `rtl/frac_div.sv` | 次 bin 小數的循序除法器 |
| `rtl/axil_regs.sv` | AXI4-Lite 暫存器、影子暫存器、計數器、錯誤旗標 |
| `rtl/dtof_fifo.sv` | 小型同步 FIFO |
| `rtl/pnr_wrapper.sv` | 布局繞線用的少腳位頂層（LFSR 事件來源、AXI-Lite 寫入/輪詢、輸出 XOR 折疊） |
| `golden/dtof_ref.py` | int64 NumPy 黃金模型，逐條實作 spec §4；也有 CLI 可由 `.evt`/`.regs` 產生 `.exp`/`.hexp` |
| `golden/float_ref.py` | 獨立的浮點 SciPy 參考（用於黃金自我測試） |
| `golden/yardsticks.py` | 浮點對照基準：log-MF + centroid、Coates 修正、Cramér–Rao 下界 |
| `sim/params.yaml`、`sim/scene.py`、`sim/photons.py` | 模擬參數、程序產生的場景、光子產生（Poisson、IRF、第一光子 pile-up）與主機 T_DET 策略 |
| `scripts/` | `gen_cases.py`（測資）、`directed_cases.py`、`golden_selftest.py`、`compare.py`、`pnr.py`、`quality.py`、`summary.py` |
| `tb/verilator/` | C++ harness（`harness.cpp`）、bind checker（`dtof_chk.sv`）、回歸與覆蓋率執行器、突變腳本 |
| `tb/cocotb/hist/` | hist_unit 的 cocotb 測試、harness、執行器、突變腳本、單獨合成腳本 |
| `tb/cocotb/top/` | dtof_top 的 cocotb 測試（暫存器、寫入順序、影子時序、計數器、錯誤旗標、除錯直方圖） |
| `formal/` | `hist_conservation.sby`（任務：prove、prove_pc、kind、kind_pc、bmc、cover）、`hist_unit_fv.svh`（性質與不變量）、`hist_conservation_fv.sv`（形式頂層）、`run_hist_formal.py`；`dtof_streams_fv.sv`、`dtof_streams.sby`、`run_streams_formal.py` 為串流協定與 framing 驗證（prove、prove_framing k=24、bmc、bmc_abc、cover、reach_c2）；`hist_conservation.sby` 另含 L 自由的 kind_l5、bmc_l5、cover_l5 |
| `vivado/` | Vivado（xc7z020）與 Vitis HLS 腳本，**尚未執行（NOT RUN）**，沒有對應數字 |
| `mk/*.mk`、`Makefile`、`run_all.sh` | 建置流程 |
| `reports/` | 所有量測結果（見下一節） |
| `build/` | 產物（測資、模擬、P&R、位元流）；`make clean` 會刪除 |

---

## 5. 如何閱讀報告

建議順序：先看 `reports/summary.json` 的總覽，再依需要看各報告。

| 報告 | 看什麼 | 目前數字 |
|---|---|---|
| `reports/summary.json` | 每條驗收標準（A1–A9 必要，其中 A4a 為 hist_unit 守恆證明、A4b 為串流協定證明；I1–I3 僅供參考）的 `pass_`、量測值、證據檔；`missing` 列出缺少的 JSON | 見下方「注意」 |
| `reports/golden_selftest.md` | 黃金模型是否正確：整數規則對精確運算的窮舉檢查，以及對浮點參考的比對 | 344,605 組窮舉；261,224 像素直方圖與 k 全同；MM = 9600 時深度最大誤差 1.141 mm（上限 1.146） |
| `reports/bitexact.md` | RTL 與黃金是否逐位元一致；每個資料集的像素數、不一致數、checker 違規數；吞吐與像素週期 | 507 次執行、809,880 深度字、0 不一致、0 違規；吞吐 1.000000；L = 10 週期中位數 1027 / 最差 1028 clk |
| `reports/coverage/summary.md` | Verilator 行與 toggle 覆蓋率，逐檔列出；`reports/coverage/annotated/` 有標註原始碼 | 行 100.00 %（222/222）、toggle 93.21 %（4189/4494） |
| `reports/json/hist_cocotb.json` | hist_unit 在 4 組參數下的每個測試結果與統計 | 48 pass / 0 fail / 1 skip（`test_saturation_65k` 只在 LOG2B_P = 4、CNT_W = 16 組態執行） |
| `reports/json/top_cocotb.json` | dtof_top cocotb 測試 | 8 pass / 0 fail |
| `reports/json/formal.json` | 每個 SBY 任務的狀態、時間、深度；`hist_unit` 之外若有 `streams` 鍵即為串流協定結果 | kind、kind_pc PASS；prove（abc pdr）TIMEOUT，34 frames；bmc 深度 39 PASS；cover 3 個達成 |
| `reports/json/mutation_top.json` | 頂層每個突變是否被抓到、靠什麼抓到 | 32/32 非等價突變被殺，2 個證明等價（共 34） |
| `reports/hist_synth.md` | hist_unit 單獨合成是否推論出區塊記憶體、有沒有乘法器 | ECP5 2 DP16KD + 492 LUT4；iCE40 8 SB_RAM40_4K + 475 LUT4；0 DSP |
| `reports/ppa_ecp5.md` | ECP5 的 Fmax 與資源；100 MHz 三個種子 | 85F：75 MHz 門檻 PASS、Fmax 95.21；100 MHz 未達成（95.21 / 95.7 / 90.26） |
| `reports/ppa_up5k.md` | UP5K 的 Fmax 與資源 | 24 MHz PASS、Fmax 29.44；LC 65.6 %、DSP 7/8 |
| `reports/pixel_rate.md` | 由週期模型（B + 4 clk）與 Fmax 算出的像素速率與 fps；4 bins/clk 列是推估 | B = 1024、75 MHz：73.0 kpx/s |
| `reports/quality.md` | 深度品質：凍結門檻、各 SBR 區間 MAE/離群/有效率、pile-up、CRLB、深度隨 shot 數浮現 | 門檻族群 44,660 像素：離群 0.0 %、inlier MAE 0.1603 bin |
| `reports/quality_gates.json` | 在 RTL 存在前凍結的門檻與資料雜湊 | outlier ≤ 1 %、inlier MAE ≤ 0.3 bin |
| `reports/host_policy.md` | 凍結後加入的 T_DET `2·h0` 下限及其影響 | 10 shots 有效率 99.6 % → 18.2 % |

閱讀品質報告的幾個名詞：

* **SBR**：窗口訊雜比 λs / λb（每 shot 的訊號光子數 / 背景光子數，pile-up 之前）。
* **離群值（outlier）**：|深度誤差| > 10 bins。**inlier MAE**：非離群像素的平均絕對誤差（bin）。
* **valid rate**：RTL 判定 valid 的像素比例；「outliers flagged invalid」是離群值中被 T_DET 正確
  標成無效的比例。在 1000 shots 時，SBR [0.03, 0.1) 的離群值有 96.2 % 被標成無效
  （`reports/quality.md`）。
* **yardsticks**：浮點對照方法，不是 RTL 的一部分。

注意：目前 `reports/summary.json` 的 `pass_` 為 `false`，原因列在 `missing`：`formal.json:streams`
（串流協定驗證尚未加入）與 `quality.json`。後者是因為 `summary.json`（18:18:21）比
`reports/json/quality.json`（18:18:45）早寫出；重新執行 `make summary` 即會讀到。`failed` 為空，
所有已有證據的必要標準都通過。

---

## 6. RTL 從哪裡開始讀

建議順序：

1. **`docs/spec.md` §4–§5。** 先知道每個輸出位元是怎麼定義的，以及 H1–H7 危障表。
2. **`rtl/hist_unit.sv`（先讀危障處理）。**
   * 檔頭註解說明兩個 bank 的角色切換與 H1–H7 對應。
   * 「active bank RMW pipeline」段：`h1`、`h2`、`base` 三行就是轉送網路（H1/H2，bank 位元在比較中
     處理 H4）；`w1_*`、`w2_*` 是最近兩筆寫入。
   * 「idle bank scan + clear」段：H5（等管線排空才開始掃描）、H6（清除寫入晚於讀取）。
   * 控制狀態段：`swap = (tl || pend) && idle_free`（H7），`in_ready = !init_q && !pend`（背壓只發生
     在重置後清除與像素首 beat）。
   * 同時對照 `formal/hist_unit_fv.svh`：P1–P4 與標為 INV 的強化不變量，就是這些危障的形式描述。
3. **`rtl/peak_unit.sv`。** 檔頭說明前端（7 點窗、補零、flush）、FIR 5 級、argmax 1 級、後端 15 個
   時脈；接著讀 `bg`、`b_diff`、`c_conf` 與輸出字的組成，再看 `rtl/frac_div.sv`（62 行）。
4. **`rtl/dtof_top.sv` 與 `rtl/axil_regs.sv`。** 影子暫存器在 SOF 被接受時載入；每個像素帶著自己的
   cfg 往下游走；欄位與 raster 計數決定 TLAST/TUSER 與除錯像素。
5. **驗證端。** `tb/verilator/dtof_chk.sv`（每像素守恆、掃描長度）、`tb/verilator/harness.cpp`
   （握手隨機化、協定監測、計數器讀回），以及 `tb/cocotb/hist/test_hist.py` 中針對 H1/H2 的
   `test_same_bin_every_cycle`、`test_alternating_bins`、`test_distance_patterns`。

讀 RTL 時可以拿 `docs/bug_log.md` 對照：B01–B03 是位元寬度與符號的陷阱（concatenation 內的
self-determined 寬度、乘法的寬度轉型、part-select 為無號），B10 是可變 part-select 讓 Yosys 推論出
乘法器的例子。

---

## 7. 限制（請一併閱讀）

* 所有資料都是模擬產生（146 個案例、261,224 像素，`reports/json/data.json`），沒有 SPAD 硬體資料，
  也沒有上板執行。
* Vivado / Vitis HLS 腳本未執行，沒有 Xilinx 數字。
* 無界形式證明的實例是 B = 16、CNT_W = 4；abc pdr 未得出結論。
* ECP5-85F 未達 100 MHz。
* 距離換算採 c = 3.0e8 m/s 慣例（MM_PER_BIN = 9600）；用真實光速應設定 9593。
