# Third-party notices

Everything in this repository is covered by the MIT license in `LICENSE`, **except** the
material listed in section 1, which keeps its own license. Section 2 lists third-party material
that is used at build or test time but is **not** stored in the repository. (This file replaces
the earlier `THIRD_PARTY.md`.)

## 1. Third-party material contained in the repository

| Files | Derived from | License | Notes |
|---|---|---|---|
| `rtl/gen/cascade_rom.hex`, `rtl/gen/cascade_stage.vh`, `rtl/gen/THIRD_PARTY_cascade.txt` | OpenCV `haarcascade_frontalface_default.xml` ("Stump-based 24x24 discrete(?) adaboost frontal face detector. Created by Rainer Lienhart."), as shipped in opencv-python-headless 4.14.0.94, sha256 `0f7d4527844eb514d4a4948e822da90fbb16a34a0bbbbc6adc6498747a5aafb0` | **Intel License Agreement For Open Source Computer Vision Library** (Copyright (C) 2000, Intel Corporation; a 3-clause BSD-style license: retain the copyright notice, the list of conditions and the disclaimer; do not use Intel's name to endorse derived products) | These files are a derived work of the cascade: the stage thresholds, stump thresholds, leaf values and rectangles are the XML's values in a hardware ROM format. The license header of the XML is reproduced **verbatim** at the top of both generated files and in `rtl/gen/THIRD_PARTY_cascade.txt`. They are regenerated from the installed XML by `make rom` (`scripts/gen_rom.py`), which writes the header again. |
| `board/ulx3s/ulx3s_haar.lpf` (pin locations and IO standards only) | `doc/constraints/ulx3s_v20.lpf` of the ULX3S board project, https://github.com/emard/ulx3s (commit 6a92cec6) | ULX3S license, MIT-style, Copyright (c) 2016-2018 EMARD; full text in section 3 | Only the pins used by the demo were copied; the file header names the source lines. |
| `docs/results/fixedpoint_example.png`, `docs/results/fixedpoint_smoke_example.png`, `board/ulx3s/gen/img_320x240.hex`, `board/ulx3s/gen/img_96x72.hex`, `board/ulx3s/doc/sim_frame_320x240.png`, `board/ulx3s/doc/sim_frame_96x72.png`, `docs/img/demo.gif` | scikit-image 0.26 sample images `astronaut` (NASA photo of Eileen Collins, "no known copyright restrictions, released into the public domain") and, as the GIF background, `coffee` ("CC0 by the photographer (Rachel Michetti)") | public domain / CC0 (as stated in the scikit-image `skimage.data` docstrings) | Grayscale crops and renderings with detection boxes drawn on top. |

The files listed in this table are **not** covered by the MIT license of this project.

## 2. Third-party material used at build/test time, not stored in the repository

| Item | Source | License | How it is obtained |
|---|---|---|---|
| OpenCV cascade XML files (`haarcascade_frontalface_default.xml`; for the golden-model stretch tests also `haarcascade_frontalface_alt.xml`, `haarcascade_frontalface_alt2.xml`, `haarcascade_eye.xml`) | opencv-python-headless 4.14.0.94 | Intel License Agreement (header inside each XML) | Read at build time from the installed package: `cv2.data.haarcascades` (`golden/haarexact/cascade.py: default_path()`). Not copied into the repository. |
| OpenCV (reference oracle) | opencv-python-headless 4.14.0.94 (PyPI) | Apache 2.0 (OpenCV), see the wheel's `LICENSE.txt` / `LICENSE-3RD-PARTY.txt` | `pip install opencv-python-headless==4.14.0.94`. The golden model and RTL reproduce OpenCV's *behaviour* (resize, cascade evaluation, groupRectangles); no OpenCV source code is copied. |
| Test images | scikit-image 0.26 bundled data (`astronaut`, `camera`, `coffee`, `chelsea`, `coins`, `moon`, `page`, `text`, `rocket`, `horse`, `brick`, `grass`, `gravel`, `clock`, `cell`, `hubble_deep_field`, `immunohistochemistry`, `retina`, `colorwheel`, `shepp_logan_phantom`) and `lfw_subset` (25x25 faces from Labeled Faces in the Wild) | per image, see the `skimage.data` docstrings (mostly public domain / CC0); **`lfw_subset` has no explicit license** | Loaded at run time by `golden/haarexact/dataset.py`; the generated datasets are cached in `build/` and are not committed. |
| `docs/img/pipeline.png` (README figure) | rendered by `make figures` (`scripts/make_figures.py`) from a synthetic scene | contains `lfw_subset` faces (no explicit license) | **Not committed** (listed in `.gitignore`); regenerate locally with `make figures`. |
| Python packages numpy, scikit-image, matplotlib, imageio, pillow, cocotb 2.1 | PyPI | their own licenses (BSD / MIT / HPND style) | installed with pip; not redistributed |
| Verilator, Icarus Verilog, Yosys, nextpnr-ecp5, prjtrellis (ecppack), SymbiYosys | upstream projects | their own licenses | installed tools; not redistributed |

No third-party RTL is included. Ideas taken from public implementations are credited in
`docs/prior_art.md`; no code from them was copied.

## 3. License texts

### Intel License Agreement (OpenCV cascade files)

Reproduced verbatim from the header of `haarcascade_frontalface_default.xml` in
`rtl/gen/THIRD_PARTY_cascade.txt` (and at the top of `rtl/gen/cascade_rom.hex` and
`rtl/gen/cascade_stage.vh`).

### ULX3S license (board/ulx3s/ulx3s_haar.lpf pin data)

```
Copyright (c) 2016-2018 EMARD

Permission is hereby granted, free of charge, to any person obtaining a copy of this hardware, software, and associated documentation files (the "Product"), to deal in the Product without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Product, and to permit persons to whom the Product is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Product.

The logotypes "EMARD", "RADIONA" and "FER" shall remain unmodified, visible, and in the original location, shape and size on the top PCB silkscreen layer.

THE PRODUCT IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE PRODUCT OR THE USE OR OTHER DEALINGS IN THE PRODUCT.
```
