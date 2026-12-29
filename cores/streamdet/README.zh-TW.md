# StreamDet 串流物件偵測器

[English](README.md) · [本次驗證紀錄](PUBLIC_STATUS.md) · [串流介面及整數運算規格](docs/contract.md)

StreamDet 以 SystemVerilog 實作整數 CNN。主設計使用四層 3×3 卷積、一層 1×1 偵測頭與三段池化。AXI4-Stream 依序送入灰階像素，各層保存需要的影像行，無須儲存整張畫面。每筆偵測結果佔一個 64 位元封包，含類別、分數、位置、中心偏移與框大小。每張畫面以結尾封包收尾。

![RTL 模擬辨識 MNIST 合成場景的範例](docs/img/demo_frame.png)

本版修正了 Yosys 0.33 合成時將有號下限 −32768 解讀為 +32768 的問題。主設計與 nano 的飽和運算都已通過 SAT 驗證。修正前的時脈及資源數字不適用於本版。完整驗證範圍和待辦項目見[驗證紀錄](PUBLIC_STATUS.md)。

## 離線檢查

在本目錄使用 Bash、GNU Make、Yosys 與 Icarus Verilog 執行下列指令。第一項會檢查兩種偵測頭的 RTL 和合成網表，第二項再窮舉 nano 偵測頭的累加器與 ROM 乘數組合。

```sh
make test-requant
make test-requant-exhaustive
```

## 模型與整機模擬

準備 Python 3.12、npm、Verilator 和 C++17 編譯器。測試會重建部分報告，建議使用工作副本。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
make test-py static static-ovl
make fetch-mnist
make FAST=1 data onnx eval gen
make test-sys J=2
```

模型與 ROM 已隨附。MNIST 資料由下載腳本驗證雜湊，來源與授權說明見[第三方聲明](THIRD_PARTY_NOTICES.md)。此處的偵測品質以合成數字場景為測試對象。其他變體包括[視訊疊圖](docs/overlay.md)、[幾何圖形](docs/shapes.md)、[PCB 缺陷偵測](docs/pcb.md)和 [iCE40 nano](docs/nano.md)。Vivado、Vitis 與實體開發板尚未執行驗證。
