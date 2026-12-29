# Third-party notices

The code in this repository was written for aruco-exact and is released under the MIT License (see
LICENSE). No third-party source file, library, font file, image file or data file is vendored (copied) into the
repository. The items below are what the project is *derived from* or *uses at run time*.

## 1. OpenCV 5.1.0 — algorithms ported (derived work)

* Origin: OpenCV, https://github.com/opencv/opencv (tag `5.1.0`) and the `opencv-python-headless==5.1.0.95` wheel.
* License: Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0).
  Copyright (C) the OpenCV Foundation and contributors; see OpenCV's `LICENSE` and `COPYRIGHT` files.
* What was done: the OpenCV source was read as the specification and the following behaviour was
  re-implemented (rewritten, not copied) in Python and Verilog so that the results are bit-identical:

| This repository | Re-implements (OpenCV 5.1.0 source) |
|---|---|
| golden/aexact/athresh.py, rtl/ae_athresh.v | `cv::adaptiveThreshold` (ADAPTIVE_THRESH_MEAN_C, BORDER_REPLICATE) — imgproc |
| golden/aexact/contours.py, rtl/ae_fbuf.v, rtl/ae_tracer.v, tests/truco_multistrip.py | `cv::findContours` RETR_LIST / CHAIN_APPROX_NONE, TRUCO tracer (`contours_truco.cpp`) |
| golden/aexact/approx.py, golden/aexact/fp64.py, rtl/ae_polyfit.v, rtl/ae_fp64mul.v, rtl/ae_i2d.v | `cv::approxPolyDP` (`approx.cpp`) and the per-contour body of aruco `_findMarkerContours` |
| golden/aexact/frontend.py, rtl/ae_candmux.v, rtl/aruco_frontend.v | candidate filters of `_findMarkerContours` (perimeter, convexity, min corner distance, border flag) |
| golden/aexact/driver.py | `aruco_detector.cpp`: `_reorderCandidatesCorners`, `filterTooCloseCandidates`, `identifyCandidates`, `_identifyOneCandidate`, `_extractCellPixelRatio`, `_getBorderErrors`; `Dictionary::identify` |

  The descriptions in docs/ (architecture.md, design-decisions.md, spec.md, walkthrough.zh-TW.md) quote
  OpenCV function and file names and describe their behaviour.
  The Python code calls OpenCV at run time (`import cv2`): the oracle `detectMarkers`, and
  `getPerspectiveTransform`, `warpPerspective`, `threshold(OTSU)`, `meanStdDev`, `pointPolygonTest`,
  `generateImageMarker`, drawing functions. OpenCV is a dependency, not redistributed.
* Apache-2.0 §4 asks derived works to carry a notice of changes: the files listed above are independent
  re-implementations whose only purpose is to reproduce OpenCV's results; they are not modified copies of
  OpenCV files.

## 2. ArUco dictionaries (marker bit patterns)

* Origin: the predefined dictionaries `DICT_4X4_50` and `DICT_6X6_250` shipped inside OpenCV
  (originally from the ArUco library, S. Garrido-Jurado, R. Muñoz-Salinas, F. J. Madrid-Cuevas,
  M. J. Marín-Jiménez, *Pattern Recognition* 47(6), 2014).
* License: part of OpenCV, Apache License 2.0.
* Use: **not committed as data.** They are loaded at run time with `cv2.aruco.getPredefinedDictionary`
  (golden/aexact/scenes.py) and rendered with `cv2.aruco.generateImageMarker`.
  The images in docs/img/ (demo.gif, demo_still.png, pipeline.png) show markers rendered this way.

## 3. scikit-image sample images (run time only)

* Origin: `skimage.data.camera`, `astronaut`, `coffee`, `chelsea` from the scikit-image package
  (scikit-image 0.26.0), used as natural-image test inputs by golden/aexact/scenes.py, tests/g1_oracle.py,
  tests/sysvec.py.
* License (per scikit-image's own docstrings): camera — CC0 (Lav Varshney); astronaut — NASA, public domain;
  coffee — CC0 (Rachel Michetti); chelsea — CC0 (Stefan van der Walt). scikit-image itself: BSD-3-Clause.
* Use: **not committed.** Loaded from the installed scikit-image package at run time. None of the committed
  images in docs/img/ contains them (pipeline.png and cycles.png use synthetic G2 scenes, demo.gif a synthetic
  background).

## 4. Fonts rendered into committed images

* docs/img/pipeline.png, docs/img/cycles.png: text rendered by Matplotlib with its bundled DejaVu Sans font
  (Bitstream Vera / DejaVu license, free to use and embed). The PNG metadata contains
  `Software: Matplotlib version3.11.2, https://matplotlib.org/`.
* docs/img/demo.gif, docs/img/demo_still.png: text rendered with OpenCV's built-in Hershey font
  (`cv2.FONT_HERSHEY_SIMPLEX`, part of OpenCV, Apache-2.0).
* No font file is included in the repository.

## 5. Tools (not redistributed)

Verilator (LGPL-3.0 / Artistic-2.0), Yosys (ISC), nextpnr (ISC), Project Trellis database (ISC / MIT),
SymbiYosys (ISC), Python packages numpy (BSD-3-Clause), numba (BSD-2-Clause), scikit-image (BSD-3-Clause),
matplotlib (Matplotlib license, PSF-based), Pillow (MIT-CMU / HPND), opencv-python-headless (Apache-2.0;
the wheel bundles further third-party libraries under their own licenses). Generated outputs (build/) are not
committed. vivado/run_xc7z020.tcl is a script for AMD Vivado (proprietary, not included, not yet run).

## 6. Literature cited in README

The papers cited in README.md (ICVIP 2022 doi:10.1145/3579109.3579129; Sensors 16(12):2139, 2016; a 2022
UnB undergraduate thesis) are cited for comparison only; no code or data from them is used.
