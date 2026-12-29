# Third-party notices

The MIT licence in `LICENSE` covers the code and text written for this project. The material below has other
sources and keeps its own licence. "Evidence" says how the licence was established (checked 2026-12-22).

## 1. Third-party material contained in this repository

### 1.1 Figures derived from Infinite-ISP RAW captures

| Files | Capture |
|---|---|
| `docs/img/hero_real_raw_to_rgb.png` | Outdoor4 |
| `docs/img/bilinear_vs_mhc_rtl.png` (lower row), `docs/img/bilinear_vs_mhc_golden.png` (part) | Outdoor4 |
| `docs/img/real_raw_to_rgb.png`, `docs/img/csi2_e2e.png` | Indoor1 |
| `docs/img/awb_loop.gif`, `docs/img/ae_loop.gif` | Indoor1 (160x120 crop) |
| `docs/img/csi2_yuv.png` | Outdoor4 (640x480 crop) |
| `docs/img/dpc_before_after.png` | ColorChecker "100 DPs", ISO100 (15x15 crops) |

* Source: https://github.com/10x-Engineers/Infinite-ISP, `in_frames/normal/`, commit
  `c620b32adaa77566735143341bdf197797b238e1`.
* Licence: Apache License 2.0, copy in `LICENSES/Apache-2.0.txt`.
* Upstream NOTICE: "Infinite-ISP / Copyright 2024, 10xEngineers".
* Changes: the captures were cropped, processed by this project's ISP (RTL or its Python twin), scaled and
  annotated.
* Evidence: `LICENSE`, `NOTICE` and `README.md` of the source repository. They name no separate licence for
  the captures, so the repository licence is taken to cover them.

The 3x3 colour-correction matrix quoted in `docs/notes_data.md` comes from `Indoor1_2592x1536_12bit_RGGB-configs.yml` in the same repository, under the same licence.

### 1.2 Figure derived from a NASA photograph

* File: `docs/img/lsc_rtl.png` (portrait of astronaut Eileen Collins).
* Source: NASA, through `skimage.data.astronaut` in scikit-image.
* Licence: no known copyright restrictions, released into the public domain.
* Evidence: the docstring of `skimage.data.astronaut` (scikit-image 0.26.0).
* No endorsement by NASA or by the person shown is implied.

### 1.3 ULX3S pin constraints

* Files: `rtl/board/ulx3s.lpf`; the pin sites in `scripts/pnr/csi2_phy.lpf`.
* Source: https://github.com/emard/ulx3s, `doc/constraints/ulx3s_v20.lpf` (sha256
  `625b462ca41465881dbe0c0f9914ec664a2ac6fea8d3e781e9e6e1bbbdacb6fd`). The lines here were written for this
  project and then checked and corrected against that file; only the pins in use are present.
* Licence: MIT-style ("modified MIT"), Copyright (c) 2016-2018 EMARD. The added condition concerns logotypes
  on the printed circuit board, which this repository does not contain.
* Evidence: https://github.com/emard/ulx3s/blob/master/LICENSE.md.

### 1.4 Tool-generated PLL module

* File: `rtl/board/pll_dvi.v`, output of `ecppll` (Project Trellis).
* Licence of the tool: ISC (https://github.com/YosysHQ/prjtrellis). The licence of generated output is not
  stated separately by the project: **unknown**. The file only holds PLL parameters.

### 1.5 ColorChecker reference colours

* Place: the 24 sRGB triplets `COLORCHECKER_SRGB8` in `golden/raw_synth.py`.
* Source: the widely reproduced BabelColor / X-Rite D65 table (pre-2014 formulation).
* Licence: **unknown**. They are published measurement values; no file was copied. "ColorChecker" is a
  trademark of its owner.

### 1.6 Licence text

* `LICENSES/Apache-2.0.txt` is the unmodified `LICENSE` file of Infinite-ISP.

## 2. Third-party material that is downloaded, not contained

`scripts/setup.sh` fetches these. They are ignored by git.

| Item | Source | Licence | Evidence |
|---|---|---|---|
| Real 12-bit RAW captures and configs (`data/ext/Infinite-ISP`) | github.com/10x-Engineers/Infinite-ISP | Apache-2.0 | its `LICENSE` |
| SymbiYosys, tag `yosys-0.33` (`tools/sby`) | github.com/YosysHQ/sby | ISC-style | its `COPYING` |
| Test images `astronaut`, `coffee`, `chelsea`, `rocket` | scikit-image package | public domain / CC0 | docstrings in `skimage/data/_fetchers.py` |
| Test images `china.jpg`, `flower.jpg` | scikit-learn package | CC BY 2.0 | `sklearn/datasets/images/README.txt` |
| Python packages (NumPy, SciPy, OpenCV, scikit-image, scikit-learn, Matplotlib, imageio, PyYAML, cocotb, yowasp-yosys, colour-demosaicing) | PyPI | each package's own | package metadata |
| Yosys, nextpnr, Project Trellis, Verilator, Icarus Verilog, Z3 | apt | each package's own | `/usr/share/doc/<package>/copyright` |

**Attribution of the CC BY 2.0 images.** scikit-learn's README credits both images to the Flickr user
*danielbuechele*, but its links for `flower.jpg` go to the Flickr account *vultilion*. The inconsistency is
upstream; the Flickr pages themselves were not checked. No figure in this repository contains either image.
They only appear as input to the simulation, and in `reports/quality.md` as frame names with PSNR values.

## 3. References that contributed no files

* The header-ECC equations in `rtl/csi2_ecc.sv` follow the MIPI CSI-2 specification and were compared with
  https://github.com/gatecat/CSI2Rx (MIT). No source code was copied.
* The demosaic kernels follow Malvar, He, Cutler (ICASSP 2004). The rounding of the bilinear demosaic and of
  the colour conversion follows the behaviour of OpenCV (Apache-2.0); no OpenCV code is included.
* openISP, fast-openISP, Infinite-ISP and AMD mini-isp are compared in `docs/positioning.md`, with short
  quotations. No code from them is included.

MIPI, CSI-2 and D-PHY are trademarks of MIPI Alliance. This project is not certified by or affiliated with
MIPI Alliance, NASA, 10xEngineers or any other party named here.
