# FPGA 影像處理加速器

[English](README.md) · [驗證紀錄](docs/verification.md) · [GitHub Actions](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/actions)

本專案整合 **12 個 FPGA 影像處理核心**，涵蓋相機取像、特徵擷取、深度估測、神經網路推論及影像壓縮。每個核心都保留自己的原始碼、參考模型、測試及建置說明。從根目錄可執行整合檢查，或直接試跑跨核心範例。

| 電路板輸入 | Sobel 邊緣強度 | 連通區域分析 |
|:---:|:---:|:---:|
| ![灰階合成電路板](examples/board.png) | ![Sobel 邊緣](examples/edges.png) | ![區域外框和重心](examples/blobs.png) |

範例將 Sobel C++ 核心輸出的整張影像，透過軟體傳給 Verilator 模擬的 SystemVerilog 連通元件分析電路。OpenCV 會獨立核對 **153,600 個像素與 114 筆區域資料**。模擬也會插入輸入停頓和輸出反壓，檢查 AXI4-Stream 傳輸。

## 執行範例

需要 Linux、Python 3.10 以上、C++17 編譯器、GNU Make 與 Verilator 5。以下以 Ubuntu 24.04 為例，建議將專案放在不含空白的路徑。

```sh
sudo apt-get install build-essential python3-venv verilator
git clone https://github.com/hihunnaer/fpga-opencv-vision-accelerator.git
cd fpga-opencv-vision-accelerator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
make demo
```

在 `build/integration/` 開啟 `blobs.png` 和 `blobs.csv` 即可查看區域外框、面積及計算重心所需的座標總和。預設保留邊緣強度大於 127、面積至少 10 像素的區域。若要處理自己的圖片，可執行 `python integration/sobel_ccl.py image.png --threshold 192 --min-area 5`。[串接說明](integration/)列出輸入限制、錯誤處理與輸出格式。

沒有安裝 Verilator 時，可先執行 `make test`，或參考 [Sobel 的 Windows 與一般電腦執行指南](docs/sobel.zh-TW.md)。

## 核心目錄

| 核心 | 版本 | 內容 |
|---|---|---|
| [相機 ISP](cores/camera-isp-3a/README.zh-TW.md) | v2.6 | MIPI CSI-2 接收、Bayer 處理、自動曝光、白平衡與對焦 |
| [Sobel](docs/sobel.zh-TW.md) | HLS | 3×3 灰階邊緣偵測、主機 C++ 驗證與 Vivado IP 匯出腳本 |
| [連通元件分析](cores/ccl-blob-dv/README.zh-TW.md) | v2.1 | 串流區域統計、游程編碼與光達距離影像前端 |
| [雙目深度](cores/census-sgm-stereo/README.zh-TW.md) | v2.0 | 硬體校正、Census 轉換、半全域匹配與視差 |
| [dToF 光達](cores/dtof-depth-engine/README.zh-TW.md) | v1.4 | 光子直方圖、峰值偵測、深度與信心值 |
| [FAST 與 BRIEF](cores/fast-brief-engine/README.zh-TW.md) | v3.0 | 多尺度特徵點、旋轉描述子與漢明距離比對 |
| [ArUco](cores/aruco-exact/README.zh-TW.md) | v2 | 標記候選區擷取與 CPU 解碼 |
| [Haar](cores/haar-exact/README.zh-TW.md) | v1.0 | 滑動視窗級聯分類器與 OpenCV 交叉驗證 |
| [TFLite NPU](cores/tflite-exact-npu/README.zh-TW.md) | v2.2 | INT8 編譯器、脈動陣列、逐層週期模型 |
| [StreamDet](cores/streamdet/README.zh-TW.md) | 輸出層修正版 | 串流 CNN 物件偵測、量化推論及飽和運算證明 |
| [JPEG](cores/jpeg-exact/README.zh-TW.md) | v4.2 | 基線與漸進式編碼、基線解碼與逐位元組比對 |
| [H.264](cores/h264-intra-rtl/README.zh-TW.md) | v2.1 | I／P 畫面、運動估計、CAVLC／CABAC 與 FFmpeg 重建驗證 |

## 驗證與打包

| 根目錄指令 | 功能 |
|---|---|
| `make list` | 列出 14 個 RTL 頂層模組及所屬核心 |
| `make test` | 檢查目錄連結和原始碼清單，並執行 Sobel 主機測試 |
| `make rtl` | 使用 Verilator 逐一檢查 11 個獨立 RTL 專案。可用 `python scripts/check_rtl.py jpeg-exact` 單獨檢查一個核心 |
| `make integration` | 測試多組門檻值、面積篩選及錯誤處理 |
| `make verify` | 依序執行主機測試、RTL 檢查、整合測試與預設示範 |
| `make dist` | 將目前 Git 提交版本打包至 `dist/fpga-opencv-vision-accelerator.zip` |

安裝 `tcl` 後可執行 Sobel 建置腳本的流程測試。H.264 首次執行會下載指定版本的 FFmpeg 原始檔並核對摘要。離線時可用 `FFMPEG_H264_CAVLC_C` 指定符合版本的檔案。詳見 [H.264 第三方聲明](cores/h264-intra-rtl/THIRD_PARTY_NOTICES.md)。

各核心有獨立的模組命名空間與相依套件。要跑完整驗證時，請進入個別目錄執行 Makefile。不同核心可能有同名模組，因此請分開編譯。Haar 需要 OpenCV 4.14，ArUco 使用 5.1，建議建立各自的 Python 虛擬環境。[驗證紀錄](docs/verification.md)標明本次重跑的項目與歷史報告的差異。尚未驗證實體板卡。

## 授權與來源

原創程式採用 [MIT 授權](LICENSE)。各核心保留自己的授權、模型、資料來源與圖表使用條款，請見[第三方聲明索引](THIRD_PARTY_NOTICES.md)。程式實作、驗證與文件整理有 AI 協助。
