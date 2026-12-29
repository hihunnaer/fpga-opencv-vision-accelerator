# Third-party notices

The [MIT license](LICENSE) covers this core's original code. The tools and
datasets below are obtained separately, with their own terms.

## Benchmark data

- [Middlebury Stereo 2014](https://vision.middlebury.edu/stereo/data/scenes2014/)
  provides the Motorcycle scene and its ground-truth disparity. The tests
  load the quarter-resolution pair through
  [scikit-image](https://scikit-image.org/docs/stable/api/skimage.data.html#skimage.data.stereo_motorcycle).
  See D. Scharstein et al., *High-Resolution Stereo Datasets with Subpixel-Accurate
  Ground Truth*, GCPR 2014. The unrectified pair is generated locally by warping
  this scene with a simulated camera model.
- The optional `make extra` step fetches eight earlier Middlebury pairs from
  [OpenCV extra test data](https://github.com/opencv/opencv_extra/tree/4.x/testdata/cv/stereomatching/datasets).
  See the [Middlebury data page](https://vision.middlebury.edu/stereo/data/)
  for the original sources and citations.

This distribution includes numerical measurements and a performance plot.
It excludes benchmark images, ground-truth maps, reconstructed scenes and
generated animations. Check the source terms before redistributing any
locally generated figures that use these datasets.

## Implementations and tools

- The SystemVerilog implements the census transform of Zabih and Woodfill
  (ECCV 1994) and the SGM recurrence of Hirschmüller (TPAMI 2008).
  The 3×3 median filter uses the 19-comparator `opt_med9` network described by
  Nicolas Devillard. No external C or RTL library is bundled.
- [OpenCV](https://opencv.org/license/) provides software comparison methods.
  NumPy, scikit-image, Matplotlib and ImageIO support evaluation and plotting.
- Verilator, Icarus Verilog, cocotb, Yosys, SymbiYosys, Z3, nextpnr, Project
  Trellis and YoWASP support verification and implementation. The optional
  Vivado script requires a separately installed vendor tool and remains untested.
  [Recorded versions](reports/versions.txt) document the original run.
