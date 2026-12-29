# FPGA 串流式 Sobel 邊緣偵測器

[English](sobel.md) · [自動測試紀錄](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/actions/workflows/ci.yml) · [HLS 報告](../reports/)

這個 3×3 Sobel 核心使用 C++ 與 Vitis HLS 開發，透過 AXI4-Stream 處理最高 **1920×1080** 的 8 位元灰階影像。你可以先在一般電腦執行同一份 C++ 核心，逐像素比對 NumPy 與 OpenCV 結果，也可以用 Vitis HLS 封裝成 Vivado IP。

| 合成電路板輸入圖 · 480×320 | 經逐像素比對的 C++ 輸出 |
|:---:|:---:|
| ![灰階電路板、晶片與走線](../examples/board.png) | ![晶片接腳、走線與導通孔的邊緣](../examples/edges.png) |

## 先在電腦上執行

準備 Python 3.10 以上與支援 C++17 的編譯器（GCC、Clang 或 MSVC），在專案根目錄依序執行。

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/build_host.py
python python/demo.py examples/board.png build/edges.png --host build/sobel_host
python -m pytest -q -ra tests
```

Windows 使用者可以開啟 Visual Studio Developer PowerShell，以 `./.venv/Scripts/Activate.ps1` 啟用虛擬環境，執行範例時改用 `--host build/sobel_host.exe`。建置腳本可用 `--cxx` 指定編譯器。若沒有編譯器，略過建置並移除 `--host` 及其路徑，即可單獨比對 NumPy 與 OpenCV。

看到 **0 pixel mismatches** 表示所有像素都一致。輸入可換成自己的 8 位元灰階圖或彩色圖。程式會將彩色圖轉成灰階、忽略透明度，保留原始尺寸。輸出可選無損 PNG 或 PGM。再次寫入同一路徑請加 `--force`。比對失敗時程式會列出第一個不一致的座標，並保留原有輸出檔。

## 影像與串流介面

- 啟動前透過 AXI4-Lite 設定寬度（3–1920）與高度（3–1080）。硬體會將超出範圍的設定值限制在上下限，主機程式會拒絕尺寸不符的影像。
- 由上到下、由左至右送入恰好 `寬 × 高` 個灰階位元組。輸出尺寸相同，最外圈一個像素固定為 0。其餘像素使用標準 3×3 Sobel 梯度計算 `min(255, |Gx| + |Gy|)`。
- 核心依照設定尺寸計算輸入像素。輸出每張影像的第一個像素令 `TUSER=1`，**每一列**最後一個像素令 `TLAST=1`。其餘欄位固定為 `TKEEP=TSTRB=1` 及 `TID=TDEST=0`。串接 DMA 時，請使用支援視訊行尾標記的端點，或先轉換封包格式。
- 兩條行緩衝搭配滑動視窗，迴圈共跑 `(高 + 1) × (寬 + 1)` 次，包含最後一列與一行的輸出。管線在有效資料區間的設計目標是每個時脈一個像素。
- 主機執行檔可直接從標準輸入讀取一張原始灰階影像，從標準輸出寫出邊緣圖。傳完最後一個位元組後需關閉輸入串流。在 POSIX shell 可執行 `build/sobel_host 640 480 < gray.raw > edges.raw`。

## 如何驗證

| 指令或報告 | 驗證範圍 |
|---|---|
| `python -m pytest -q -ra tests` | NumPy 與 OpenCV 比對、彩色轉灰階、錯誤輸入、最高 1080p 的 C++ 測試、連續切換影格尺寸、六個 AXI 控制欄位，以及 Tcl 流程選擇 |
| `python python/golden.py` 後接 `git diff --exit-code -- data` | 重新產生七組固定的測試影像與 PGM 參考答案，確認與提交版本相同 |
| `(cd data && ../build/sobel_tb)` | 用獨立 C++ 測試平台檢查七組影像，偵測像素錯誤、遺漏、多餘輸出及未讀輸入 |
| [原始 Vitis 協同模擬報告](../reports/sobel_accel_cosim.rpt) | 使用 xsim 的 Verilog 協同模擬已通過原始七組測試，當時比對像素值、TUSER 與 TLAST |

[GitHub Actions](../.github/workflows/ci.yml) 會重新產生測試資料並執行 pytest。找不到 C++ 編譯器時會略過編譯測試。Tcl 測試需要 `tclsh`，使用模擬指令驗證流程。主機版透過 `SOBEL_HOST`、FIFO 和原生整數運算執行[相同的核心程式](../src/sobel.cpp)，驗證影像內容及串流欄位。它沒有模擬時脈、完整的 HLS 任意位寬運算或 AXI 反壓。

## 匯出 Vivado IP

請使用 Vitis HLS 2024.1，並將專案置於不含空白的路徑。Linux 請先載入 Xilinx 環境設定，或把 `VITIS_HLS` 設為執行檔路徑。

```sh
bash scripts/run_hls.sh export
```

Windows 腳本也會建立 Python 環境、重建測試資料並執行 pytest。可透過 `-VitisHls` 指定安裝路徑。

```powershell
.\scripts\run_all.ps1 -Mode export
```

| 模式 | 最後執行的步驟 |
|---|---|
| `csim` | C 模擬 |
| `synth` | HLS 合成 |
| `cosim` | Verilog 協同模擬 |
| `export` | 協同模擬通過後封裝 Vivado IP |

每個模式都會先執行前面的步驟。兩個啟動腳本預設為 `cosim`。若直接執行 `vitis_hls -f scripts/run_hls.tcl`，則預設為 `synth`。每次執行都會重建 `build/hls_prj`。啟動腳本會將紀錄寫到 `build/hls_run.log`，新報告位於 `build/hls_prj/sol1/{syn,sim}/report`。

匯出成功後會產生 **`build/sobel_accel.zip`**。若執行失敗，目錄中可能仍有上次成功的檔案，請先檢查結束狀態。解壓縮後將該目錄加入 Vivado 的 IP 儲存庫，連接視訊串流、AXI4-Lite 控制、時脈及重置信號。控制暫存器位址以當次產生的對照表為準。啟動資料來源之前，先讓下游接收端準備就緒。

## 硬體數據與限制

[儲存庫中的合成報告](../reports/sobel_accel_csynth.rpt) 來自 Vitis HLS 2024.1，目標元件為 `xc7z020clg400-1`。以下為原始 HLS 執行結果。

| 指標 | 數值 |
|---|---|
| 估計時脈週期 | 6.508 ns，目標 10 ns，不確定度 2.70 ns |
| LUT / FF | 1,194 / 936 |
| BRAM_18K / DSP | 2 / 1 |
| 1920×1080 延遲 | 2,076,610 個時脈，100 MHz 下約 20.77 ms |
| 原始協同模擬最大延遲 | 80×60 影像共 4,983 個時脈 |

輸入不足時硬體會持續等待，目前沒有逾時或依 TUSER 重新同步的機制。隨機反壓、Vivado 佈局繞線與實體板卡尚未驗證。專案提供 IP 核心，未包含特定板卡的區塊設計與驅動程式。請在 Vitis 執行 `export` 以驗證擴充後的測試平台並建立新的 IP 封裝。

採用 [MIT 授權](../LICENSE)，Xilinx 標頭檔由 Vitis HLS 提供。
