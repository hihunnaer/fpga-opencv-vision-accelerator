# 逐模組導讀

建議講解順序：**先講驗證架構，再講資料流，最後挑一個模組深入**（推薦 CAVLC 或 I_PCM fallback，最能顯示對標準的理解）。

---

## 0. 一張圖講完整個系統

```
AXIS 4:2:2 ─► h264_frontend ─► MB-row 緩衝 (2 bank, EBR) ─► h264_mb_core (stage A) ─► level 封包 (ping-pong) ─► h264_bs_ctrl (stage B) ─► AXIS bytes (Annex-B)
                                                              │                                                     ├ h264_cavlc_blk
                                                              └► 重建 MB (ping-pong) ─► AXIS 32-bit debug 埠        ├ h264_bit_packer
                                                                                                                    └ h264_ep_insert
```
- stage A 負責「跟像素有關的事」：預測、模式決策、轉換量化、重建。**intra 預測的左/上相依性全部封閉在 stage A 裡**。
- stage B 負責「跟語法有關的事」：標頭、CAVLC、位元打包、防競爭碼。**nC（鄰居 TotalCoeff）的上下文全部封閉在 stage B 裡**。
- 兩者之間只靠一個 ping-pong 的 level buffer 交接，所以 stage B 晚一個 MB 也不會拖住 stage A。

## 1. 驗證架構（先講這個，最有說服力）
| 層 | 比對 | 檔案 |
|---|---|---|
| L0 | CAVLC 表格從 FFmpeg 原始碼「解析」產生，再做 prefix-free/Kraft 檢查 | `tools/gen_cavlc_tables.py` |
| L1 | Python golden 編碼 → FFmpeg 解碼 == golden 重建（1572 張，0 mismatch） | `scripts/gate_golden_oracle.py` |
| L2 | 每個子模組 cocotb 單元測試對 golden，含窮舉邊界 + mutation testing | `tb/unit/*` |
| L3 | Verilator 全系統：RTL bytes == golden bytes；RTL 重建 == golden 重建 == FFmpeg 解 RTL bytes | `tb/verilator/run_system.py` |

驗證策略：「golden 和 RTL 可能一起錯，所以我讓 FFmpeg 解碼 *RTL 自己吐出來的 bytes*，再和 RTL 自己的重建比；兩邊重建只要差一個像素，就代表 encoder/decoder drift。」

## 2. `golden/h264_golden.py`（參考模型）
- `encode_frame()` → 每個 MB 呼叫 `encode_mb()`。
- `encode_mb()` 的順序就是硬體的順序：模式決策 → luma 16 個 4x4 轉換 → DC Hadamard → 量化 → chroma → **PCM 判斷** → 重建 → 寫語法。
- 關鍵函式：`fwd4x4`、`hadamard4x4`、`quant`、`dequant_ac`、`idct4x4`（先水平後垂直，順序會影響 `>>1` 的捨入）、`pred_luma16`（Plane 模式：`H'`、`V'`、`a,b,c`）、`cavlc_block`（coeff_token → T1 符號 → levels → total_zeros → run_before）。
- `RangeCheck`：檢查解碼端所有中間值都在 int16 內（標準要求；FFmpeg 也用 int16 存）。

## 3. `rtl/h264_frontend.sv`（AXIS 輸入 + MB-row 緩衝）
- 每拍收一個像素：`[7:0]=Y`，`[15:8]` 偶數 x 是 Cb、奇數 x 是 Cr。
- 4 個像素打包成一個 32-bit word 寫入 EBR（luma 16 行 × 2 bank）。
- 4:2:2 → 4:2:0：偶數行的 chroma 先存在 line memory，奇數行到時算 `(a+b+1)>>1` 寫入 chroma bank。
- 協定錯誤：從出錯那一行的 x=0 開始，剩下的畫面填 128，讓編碼器仍輸出**合法**的一張圖，然後丟棄資料直到下一個 SOF。理由：串流式編碼器已送出的 bytes 收不回來。

## 4. `rtl/h264_mb_core.sv`（stage A，最大的模組）
狀態機一個 MB 走一輪：
1. `S_TOPRD`：從 top line buffer 讀上一 MB row 的最後一列重建值。top-left 在被左邊 MB 覆蓋之前先存起來（`tl_*`）。
2. `S_SETUP`：算 DC 預測值、Plane 參數（`h264_plane16_setup`/`h264_plane8_setup`）。
3. `S_LSAD`/`S_CSAD`：一拍 4 個像素，同時算 4 種模式的 SAD。**預測值在 RAM 位址那一拍就算好並打一拍暫存**，和 RAM 讀出的資料對齊（這是時序收斂的關鍵修改）。
4. `S_DECIDE`：依模式編號順序掃描、嚴格小於才換 → 同分取編號小的。
5. `S_FRD/S_FTX/S_FQ`：每個 4x4 block：讀 4 列 → 殘差 → `h264_fwd4x4` → 4 條 `h264_quant` lane。
6. `S_DCH/S_DCQ`：DC Hadamard（暫存一拍）後量化。
7. `S_RSETUP/S_DCY`：luma DC 反量化拆成「反 Hadamard 暫存」+「每拍 4 個縮放」。
8. `S_RRD/S_RTX/S_RWR`：dequant → IDCT → 加預測 → clip → 寫重建 buffer、top line、左邊欄。
9. `S_PCM`：任一 |level| > 2063 時，重建 = 原始像素，並把原始像素寫進 level buffer 給 stage B 用。

## 5. `rtl/h264_bs_ctrl.sv`（stage B）
- `B_HDR`：17 個步驟輸出 start code、NAL header、SPS、PPS、slice header（固定欄位寫死常數，寬高/QP/idr_pic_id 用 Exp-Golomb 模組）。
- `B_MBHDR`：`mb_type = 1 + pred + 4*cbp_c + 12*cbp_l`、`intra_chroma_pred_mode`、`mb_qp_delta=0`。
- block 序列 `bi`：0 = luma DC，1–16 = luma AC，17–18 = chroma DC，19–26 = chroma AC；沒有係數要送的 block 直接跳過。
- nC：當前 MB 的 16+8 個 TotalCoeff、左邊 MB 的右欄、上方 MB 的下列（存在每個 MB 欄一筆的 RAM）。I_PCM MB 全部記 16。

## 6. `rtl/h264_cavlc_blk.sv`
- start 時把 16 個係數暫存，接著兩級管線分析：非零位置、TotalCoeff（popcount）、最高三個非零係數位置 → TrailingOnes 與符號。
- 之後每拍吐一個 codeword：TOKEN（coeff_token + T1 符號）→ 每個 level 一個 → total_zeros → run_before。
- level 編碼的 escape：suffixLength=0 時 levelCode 14–29 用 prefix 14 + 4-bit suffix；超過用 prefix 15 + 12-bit suffix。細節見 `docs/cavlc_notes.md`。

## 7. `rtl/h264_bit_packer.sv` + `rtl/h264_ep_insert.sv`
- packer：接受最多 32 bits 的命令，`align` 補 0 到 byte 邊界，`ep` 旗標跟著 byte 走（start code 與 NAL header 不做 EP）。
- EP：payload 中連續兩個 0x00 後面若是 ≤ 0x03，先插 0x03。

## 8. 可以主動講的「設計取捨」
- 為什麼 I_PCM fallback 而不是截斷 level？（見 design-decisions §5）
- 為什麼兩級 MB pipeline？（stage A 676 cycles/MB；stage B 依資料量變動）
- 時序從 19 MHz 拉到通過的過程（bug_log #3、#4：Yosys 把 `idx*5` 的 part-select 合成成乘法器）。
