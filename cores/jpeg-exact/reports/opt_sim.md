# v4.0 G3: encoder RTL with OPTIMIZE == Pillow optimize=True

150 cases (gray / 4:4:4 / 4:2:0, q 1..100, sizes 1x1 .. 320x240), each frame streamed twice, random TVALID gaps and TREADY profiles (bursty / 50 / 10 / 90 %):

* optimized output == Pillow optimize=True byte for byte: **150/150**
* same frames with OPTIMIZE = 0 == Pillow (standard tables): 150/150
* golden == Pillow on the same frames: 150/150
* decoder RTL on every optimized file, pixels == Pillow decode: 150/150
* size: optimized 154530 bytes vs standard 230766 bytes (**33.04 % smaller**)
* directed control-path scenarios: 5/5 (two_files ok, opt_then_std ok, size_change ok, copies_differ ok, softreset_between ok)

Overall: **PASS** (5.9 s)
