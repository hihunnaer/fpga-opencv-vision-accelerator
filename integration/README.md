# Sobel to connected components

Run the [Sobel C++ kernel](../src/sobel.cpp) on the [480×320 board](../examples/board.png) and send its 8-bit edge map to the [SystemVerilog blob detector](../cores/ccl-blob-dv/rtl/ccl_top_rc.sv). OpenCV independently checks every pixel and each component's position, size, area and coordinate sums.

## Run

Use Linux, Python 3.10+, a C++17 compiler, GNU Make and Verilator 5 (tested with 5.020). Use a checkout path without spaces. In the repository root, activate your Python environment and run

```sh
python -m pip install -r requirements.txt
python integration/sobel_ccl.py
python -m pytest -q integration
```

The default run checks **153,600 pixels and 114 blobs**. The RTL compares each edge value with 127 using a strict greater-than test and reports 8-connected regions containing at least 10 pixels. To try a different configuration, run

```sh
python integration/sobel_ccl.py examples/board.png --threshold 192 --min-area 1
```

You can substitute a grayscale or color 8-bit image, 3–1024 pixels on each side. The driver converts color inputs to grayscale and preserves the dimensions. Thresholds range from 0 to 255. The recycling engine uses a 1,024-entry label table. Completed regions release their labels. The marker saturates at 65,535, so the full result count is checked against the 32-bit register. The command exits with an error on overflow, a malformed frame or any mismatch.

## Inspect the result

Each successful run replaces five files in `build/integration/`.

| File | Contents |
| --- | --- |
| `metrics.json` | Simulated CCL cycles, stalls, counts and peak live labels |
| `edges.png` | Sobel magnitude returned by the C++ kernel |
| `mask.png` | OpenCV threshold reference before area filtering |
| `blobs.png` | Green RTL bounding boxes and orange centroids over the reference mask |
| `blobs.csv` | Verified RTL records, sorted by position. Coordinates start at the upper left, with the first pixel at (0, 0). Divide each coordinate sum by area to recover the centroid. |

The [existing CCL testbench](../cores/ccl-blob-dv/tb/verilator/harness_rc.cpp) configures the RTL via AXI4-Lite and drives AXI4-Stream with deterministic input gaps and output back-pressure. It checks the results against a C++ flood fill and enables SystemVerilog assertions. The Python driver compares sorted records with `cv2.connectedComponentsWithStats` to allow different label orderings. The tests cover five threshold and area settings, a deliberately corrupted centroid sum and CLI safeguards.

The handoff between the two kernels is a complete frame in software. This verifies data and the simulated CCL interface. For direct RTL streaming see the [grayscale](../pipelines/inspection/) and [camera](../pipelines/camera_inspection/) versions. Physical interconnect remains untested.

## 繁體中文

在專案根目錄執行上方指令，即可將 Sobel C++ 核心的輸出交由 Verilator 模擬的 CCL 電路處理。預設使用 480×320 電路板圖，保留邊緣強度大於 127、面積至少 10 像素的八連通區域。OpenCV 會獨立核對全部 153,600 個像素與 114 筆區域資料。結果存放於 `build/integration/`，開啟 `blobs.png` 可查看綠色外框與橘色重心。兩個核心透過軟體傳遞整張影像，尚未驗證實體板上的串接與時序。
