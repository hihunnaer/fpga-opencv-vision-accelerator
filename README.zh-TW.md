# fpga-opencv-vision-accelerator

[English](README.md)

以 C++ 撰寫、用 Vitis HLS 2024.1 合成的串流式 3x3 Sobel 邊緣偵測器，影像走 AXI4-Stream，控制走 AXI4-Lite。RTL 輸出與 NumPy 黃金模型逐位元比對一致，黃金模型再與 OpenCV 交叉驗證。

## 功能

```
            AXI4-Lite（寬、高、start/done）
                        |
 AXI4-Stream  +---------v----------+  AXI4-Stream
 8 位元灰階 ->| 行緩衝（第 y-2 列）|-> 8 位元邊緣強度
 TUSER=SOF    | 行緩衝（第 y-1 列）|   TUSER=SOF、TLAST=EOL
 TLAST=EOL    | 3x3 視窗 -> |Gx|+|Gy|，飽和到 255
              +--------------------+
```

- 內部像素輸出 `min(255, |Gx| + |Gy|)`，畫面最外圈一個像素固定輸出 0。
- 每個時脈處理一個像素（`PIPELINE II=1`），兩條行緩衝最大支援 1920x1080，畫面尺寸在執行時設定。
- 迴圈跑 `(高+1) x (寬+1)` 次，最後一列與最後一行不需要額外的排空階段，輸出畫面與輸入同尺寸。

## 驗證

| 步驟 | 工具 | 結果 |
|---|---|---|
| 黃金模型對 OpenCV `cv2.Sobel`（內部像素）、邊界、飽和、輸入檢查 | pytest | 16 項通過 |
| C 模擬，7 張合成畫面，比對像素與 TUSER/TLAST | Vitis HLS csim | 0 筆不符 |
| C/RTL 協同模擬，同樣 7 張畫面 | Vitis HLS cosim（xsim、Verilog） | Pass，0 筆不符 |

測試畫面由固定亂數種子產生（`python/golden.py`）：漸層 64x48、棋盤 32x32、雜訊 61x37、幾何圖形 80x60、3x3、3x17，以及用來測飽和的 0/255 畫面。

## 合成估計

Vitis HLS 2024.1、`xc7z020clg400-1`、目標時脈 10 ns。完整報告在 [`reports/`](reports)。

| 指標 | 數值 |
|---|---|
| 估計時脈週期 | 6.508 ns（目標 10 ns，不確定度 2.70 ns） |
| LUT / FF | 1194 / 936（佔元件 2% / 不到 1%） |
| BRAM_18K / DSP | 2 / 1 |
| 吞吐量 | 每個時脈 1 個像素 |
| 1920x1080 延遲 | 2,076,610 個時脈 = 100 MHz 下 20.77 ms |
| 協同模擬延遲（80x60） | 4983 個時脈 |

## 重現

需要 Vitis HLS 2024.1 與 Python 3.10 以上。Windows：

```powershell
.\scripts\run_all.ps1
```

腳本會建立 `.venv`、重新產生 `data/`、跑 pytest，再跑 csim、csynth、cosim。只跑部分 HLS 流程：`vitis_hls -f scripts/run_hls.tcl csim`（或 `synth`、`cosim`）。專案路徑不能含空白，Xilinx 工具不支援。

## 目錄

`src/` HLS 原始碼 · `tb/` 自我檢查測試平台 · `python/` 黃金模型與測試向量產生器 · `tests/` pytest · `scripts/` Tcl 與 PowerShell · `data/` 產生的測試向量 · `reports/` 工具報告

## 限制

- 資源與時序數字是 HLS 估計值。還沒跑 Vivado 佈局繞線，實作後的時序與用量未知。
- 沒有在實體開發板上執行過，也沒有 Vivado block design、影像來源／輸出或驅動程式。
- 那 1 個 DSP 來自攤平迴圈的邊界乘法，尚未最佳化掉。
- 反壓與輸入停頓只有 HLS 協同模擬預設涵蓋的程度，沒有隨機停頓測試。
- 輸入畫面若比設定的 `寬 x 高` 短，核心會一直等輸入；沒有逾時或依 TUSER 重新同步的機制。
- 只支援灰階。小於 3 的尺寸會被限制為 3。

## 授權

MIT，見 [LICENSE](LICENSE)。本專案不散布 Xilinx HLS 標頭檔。
