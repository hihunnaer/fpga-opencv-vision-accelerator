# Prior art: FPGA / HLS Viola-Jones (Haar cascade) face detectors

Survey date: 2026-12-09. Purpose: support an honest "how haar-exact differs from existing work" box in the README.

Verification levels used below:

- **[code]**: checked by reading the source at the pinned commit (files fetched into a local reference directory, `tools/ref/`, which is not part of this repository).
- **[doc]**: checked by reading the project's own README or report.
- **[abstract]**: only bibliographic or abstract-level text and search-engine snippets were available. The full paper could not be fetched from this session (non-GitHub hosts such as cseweb.ucsd.edu, eecg.utoronto.ca, csl.cornell.edu, dejazzer.com and typeset.io were not reachable). Treat these rows as **unverified** in their details.

## 1. Surveyed implementations

### 1.1 cornell-zhang/facedetect-fpga (HLS; basis of the Rosetta benchmark)
- URL: https://github.com/cornell-zhang/facedetect-fpga, HEAD `515ddd9d5f9ad9636c5bd9c5e080d787741de2ec` (from `git ls-remote`, 2026-12-09).
- Paper: "Accelerating Face Detection on Programmable SoC Using C-Based Synthesis", FPGA 2017 (title from the README; the author list, Srivastava/Dai/Manohar/Zhang, is from memory and **unverified**). [abstract]
- Cascade [code]: hard-coded C headers with `TOTAL_STAGES 25`, `TOTAL_NODES 2913`, and 9 classifiers in stage 0. These counts match OpenCV's `haarcascade_frontalface_default.xml`, but the repo does not name the XML. The cascade is **re-quantized to integers**: rectangle weights ×4096 (e.g. `* -4096`, `* 12288`), node thresholds ×4096 as integers (e.g. `-129 * stddev`), and leaf values as small integers (e.g. `142`, presumably ×256 and truncated).
- Arithmetic [code]: `ap_uint` integral images (II 18 bit, SII 26 bit). The stddev is computed over a 25×25 integral window using `(WINDOW_SIZE-1)^2 = 576` as N (OpenCV uses a 1-pixel-inset normalization rectangle). The square root `int_sqrt` is an **approximation** built from a 65536-entry LUT as `sqrt(hi16)<<8 + sqrt(lo16)`, which is not an exact integer sqrt. The stage test is `stage_sum < 0.4*stages_thresh_array[i]`, so stage thresholds are scaled by an empirical 0.4 factor.
- Pyramid [code]: scale factor 1.2 with **nearest-neighbour** downscaling through 16.16 fixed-point ratios (`x_ratio = (w1<<16)/w2 + 1`). This is not OpenCV's INTER_LINEAR(_EXACT). `groupRectangles` is in the C code.
- Evaluation [doc]: visual. The README says "Make sure that all the faces have been detected and marked using rectangles" on a 320×240 PGM test image. No accuracy numbers and no comparison against OpenCV.
- Target [doc]: ZC706 (Zynq XC7Z045), Vivado HLS/SDSoC 2016, "30 fps" at 320×240.
- Rosetta suite: https://github.com/cornell-zhang/rosetta, HEAD `2feed1ce02d871603bf1fc344a65051837ac780f`. Its README says face detection is "adopted from our open-source Haar face detection implementation" and reports 30.3 fps on ZC706 and 46.5 fps on AWS F1. [doc]
- Derivative: inaccel/face-detect, https://github.com/inaccel/face-detect, HEAD `ccf0a8cacf823cc90fbf5e4969eea20c4d322377`. Its kernel is "provided from Cornell Zhang, Rosetta GitHub repository" and "tweaked", targeting Alveo U200 and AWS F1. No accuracy data. [doc]

### 1.2 lulinchen/face_detect_open (hand-written Verilog)
- URL: https://github.com/lulinchen/face_detect_open, HEAD `0fedcc738248a65c04f42002ba51135e0f1da820` (commit date 2018-11-29).
- Cascade [code]: the C reference model is the 5KK73 GPU assignment code (author header: Francesco Comaschi, TU/e), shipped as `class.txt` and `info.txt`. It has 25 stages with 9/16/27/32/... classifiers per stage, matching OpenCV `frontalface_default`. Values are integer re-quantized (first weight `-4096`).
- Arithmetic [code]: integer variance with an RTL `sqrt_root2` module. The C model uses `int_sqrt` and the same `0.4*stages_thresh_array[i]` rule, with the comment "the number '0.4' is empirically chosen for 5kk73". Downscaling in the C model is nearest-neighbour with 16.16 ratios.
- Evaluation [doc]: README: "The final detection result is not very good. there is a lot missed and false detection." No quantitative comparison.
- Target [doc]: Xilinx KCU105 (Kintex UltraScale). 1080p HDMI input is downscaled to 480×270. README says "The detection speed is slow". No fps is given.

### 1.3 risto97/cascade_classifier (PyGears / SystemVerilog + Python + C models)
- URL: https://github.com/risto97/cascade_classifier, HEAD `1a2f9d69ab7c440a8289f493a56aa9525e393129` (commit date 2019-10-17).
- Cascade [code]: parses OpenCV `xml_models/haarcascade_frontalface_default.xml` directly ("using pretrained model from opencv"). Quantization in `python_utils/cascade.py`: rect weight ×4096, node threshold `int(4096*t)`, leaves `int(256*v)`, stage threshold `0.4*255*t`. This is the same 5KK73-style rescaling, including the 0.4 factor.
- Arithmetic [code]: the square root is a 256-entry LUT (`sqrt_approx.py`, which itself prints the relative error). The pyramid uses scale factor 1/0.75 with nearest-neighbour 16.16 ratios.
- Evaluation [code]: `opencv_test.py` runs `cv2.CascadeClassifier.detectMultiScale` for **timing and visual display only**. There is no window-level or rectangle-level equality check against OpenCV.
- Target [code]: `xc7z020clg400-1` (MYIR MYS-7Z020 board). No fps stated in the repo.

### 1.4 Irgens et al., HardwareX 2017 / eigenpi/Face-Detection-on-FPGA (VHDL)
- Paper: P. Irgens, C. Bader, T. Lé, D. Saxena, C. Ababei, "An efficient and cost effective FPGA based implementation of the Viola-Jones face detection algorithm", HardwareX 1 (2017) 68–75. [abstract]
- Code: https://github.com/eigenpi/Face-Detection-on-FPGA, HEAD `515e6113034cb2699a74272d9e53551f59febe40`. It contains a Quartus 15.1 project zip and `E50FinalReport.pdf`. I read the report (`pdftotext`) but did not unpack the VHDL zip.
- Cascade [doc]: "25 strong stages", 24×24 window, features of up to three rectangles. The software baseline is the 5KK73 code (report ref. [11]). The report does not say whether the cascade is OpenCV's XML.
- Arithmetic [doc]: variance normalization is implemented, but N = 576 "is approximated to 512 for division via bit shifting". Grayscale comes from RGB444 through shift-based luma. Pyramid scaling is done by read-address manipulation with a whole-number scale factor and 8 pyramid levels.
- Evaluation [doc]: FPS and "number of faces detected" on 3 test photos (1, 6 and 53 faces). No comparison with OpenCV detections.
- Target [doc]: Terasic DE2-115 (Cyclone IV E), OV7670 camera, 320×240, **4.4 fps** average.

### 1.5 Cho, Mirzaei, Oberg, Kastner, "FPGA-based face detection system using Haar classifiers", FPGA 2009 (DOI 10.1145/1508128.1508144) [abstract]
- Verilog on Xilinx Virtex-5. The abstract describes producing an integral-image window in one clock cycle and evaluating classifiers in parallel. A companion paper is "Parallelized architecture of multiple classifiers for face detection", ASAP 2009.
- Secondary sources quote 91.3 % detection rate and "60 fps for VGA". **Not verified** against the full text. Cascade source, number formats and normalization were also **not verified**. No public code found.

### 1.6 Hiromoto, Sugano, Miyamoto, "Partially parallel architecture for AdaBoost-based detection with Haar-like features", IEEE TCSVT 19(1), 2009 (DOI 10.1109/TCSVT.2008.2009253) [abstract]
- Partially parallel execution that gives more hardware to the early cascade stages, plus input-image scaling. Virtex-5 XC5VLX330, 160 MHz, 30 fps at 640×480 (per a secondary thesis review).
- Cascade source and number formats were **not verified**. No public code found.

### 1.7 Brousseau & Rose, "An energy-efficient, fast FPGA hardware architecture for OpenCV-compatible object detection", FPT 2012; Brousseau M.A.Sc. thesis, U. Toronto, 2012 [abstract]
- This is the closest in spirit: the design runs **OpenCV-format Haar cascades**. Per the abstract, it reports 59× the speed and 13.5× the energy efficiency of a same-generation mobile processor. The paper says the authors "evaluated the accuracy of our detectors, and compared them to Haar Cascades from OpenCV".
- What "OpenCV-compatible" means in detail (loading the XML classifiers versus identical decisions per window) was **not verified**. The full text was unreachable from this session. Check it before making any absolute claim against this work.

## 2. Comparison table

| Work | Code / version | Cascade | Numbers / normalization | Pyramid | Evaluation vs OpenCV | Target / speed |
|---|---|---|---|---|---|---|
| cornell-zhang/facedetect-fpga (+ Rosetta, inaccel) | `515ddd9` (Rosetta `2feed1c`, inaccel `ccf0a8c`) | 25 stg / 2913 nodes (= frontalface_default), hard-coded, integer re-quantized (×4096, ×256) | ap_uint II; var-norm with approximate LUT sqrt; N=576; stage thr ×0.4 | NN, 16.16 ratio, ×1.2 | Visual only [doc] | ZC706, 30 fps @320×240; F1 46.5 fps |
| lulinchen/face_detect_open | `0fedcc7` | 5KK73 tables (= frontalface_default), integer re-quantized | Integer var + RTL sqrt; stage thr ×0.4 | NN (C model) | None; author: "a lot missed and false detection" | KCU105, 480×270, "slow" |
| risto97/cascade_classifier | `1a2f9d6` | OpenCV XML parsed, re-quantized (×4096, ×256, 0.4·255) | 256-entry LUT sqrt | NN, ×1/0.75 | cv2 run for timing/visual only | XC7Z020, fps n/a |
| Irgens et al. 2017 (eigenpi) | `515e611` + HardwareX paper | 25 stages; origin not stated in report | Var-norm with N≈512 (shift) | Integer scale, 8 levels | Face counts / fps only | DE2-115, 4.4 fps @320×240 |
| Cho et al. 2009 | no code found | not verified | not verified | not verified | reported detection rate (unverified) | Virtex-5; "60 fps VGA" (unverified) |
| Hiromoto et al. 2009 | no code found | not verified | not verified | input-image scaling | not verified | Virtex-5, 30 fps VGA (secondary source) |
| Brousseau & Rose 2012 | no code found | OpenCV Haar cascades ("OpenCV-compatible") | not verified | not verified | accuracy compared to OpenCV cascades (detail unverified) | FPGA vs mobile CPU: 59×, 13.5× energy |
| **haar-exact (this project)** | this repo | stock `haarcascade_frontalface_default.xml`, values taken unchanged | OpenCV-identical: var gate `nf > 484²·100`, float32 `(float)(v*vnf)`, double stage sums, stage-0 skip rule | INTER_LINEAR_EXACT, stripe row limit | **Window-level accept set equal to cv2.CascadeClassifier**; groupRectangles in driver | ECP5 (fill in) |
| Author's earlier project: Sobel HLS | — | — | — | — | — | <one line TBD> |
| Author's earlier project: rtl-portfolio | — | — | — | — | — | <one line TBD> |
| Author's earlier project: pcb-aoi | — | — | — | — | — | <one line TBD> |

## 3. Claims you can safely make (scoped to this survey)

1. "Every open-source FPGA/HLS Viola-Jones implementation we inspected at source level (cornell-zhang/facedetect-fpga and its Rosetta and inaccel derivatives, lulinchen/face_detect_open, risto97/cascade_classifier) re-quantizes the OpenCV frontal-face cascade to integers and approximates the variance square root." [code]
2. "Three of them (facedetect-fpga, face_detect_open, risto97) also scale stage thresholds by an empirical factor of 0.4 inherited from the 5KK73 teaching code, so by construction they do not reproduce OpenCV's stage decisions." [code]
3. "None of the surveyed implementations uses OpenCV's bilinear (INTER_LINEAR_EXACT) pyramid. The inspected ones use nearest-neighbour or integer-step scaling." [code/doc for 1.1–1.4; not verified for the papers, so restrict the wording to "the open-source implementations we inspected"]
4. "None of the surveyed open-source implementations claims, or tests for, window-level equality with cv2.CascadeClassifier. Their evaluations are visual, face counts, fps, or (in one case) self-described as inaccurate." [code/doc for 1.1–1.4]
5. Safer variant for the papers: "We found no published FPGA Viola-Jones work that claims bit-exact, window-level agreement with OpenCV. Brousseau & Rose (FPT 2012) target OpenCV-compatible cascades and compare accuracy with OpenCV, but we could not verify whether that means identical per-window decisions." Avoid saying "first ever" or "no one has done this": the papers in 1.5–1.7 were not read in full, and the survey is not exhaustive.

Claims to **avoid** without further checking:
- Any statement about Cho 2009 or Hiromoto 2009 number formats or cascade origin.
- That Brousseau & Rose are *not* exact. This is not verified either way.
- Any resource or fps comparison with haar-exact (different devices, resolutions and definitions of fps).

## 4. Unverified items / to-do before publishing
- Read the full texts of Cho 2009, Hiromoto 2009 and Brousseau 2012 (thesis), plus the Srivastava FPGA'17 paper, and update the [abstract] rows.
- Optionally unpack the eigenpi VHDL zip to confirm cascade origin and number widths.
- Fill in the three "author's earlier project" lines.
- Xilinx/AMD Vitis Vision library: a search found no Haar-cascade function in its documented function list (it offers a CNN-based face detector in Vitis AI instead). This is a negative search result, not proof of absence.

Local reference copies (read-only use, not part of this repository): `tools/ref/facedetect-fpga/` (selected files at `515ddd9`), `tools/ref/lulinchen_face_detect_open/`, `tools/ref/risto97_cascade_classifier/`, `tools/ref/eigenpi/` (README + report PDF/txt).
