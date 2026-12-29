# v2.0 RD: CAVLC vs CABAC, golden CABAC vs libx264 Main

Fixed QP [18, 22, 26, 30, 34, 38, 42].  Intra: 8 photos 320x240, all-intra (I16 + I4).  P: 4 QCIF sequences, IDR + 11 P (pans of 2..5 px / picture over photos, moving pattern).  Rate = slice NAL bytes; PSNR-Y averaged over pictures.  Every golden CABAC stream decoded by FFmpeg == golden reconstruction: **yes**.

| comparison | intra (8 photos) | IDR + P (4 sequences) |
|---|---|---|
| CABAC bytes saved vs CAVLC at equal QP (same decisions, same PSNR) | 7.8 % | 16.5 % |
| BD-rate golden CABAC vs golden CAVLC | -7.6 % | -16.4 % |
| BD-rate x264 Main, our tools vs golden CABAC (negative = x264 smaller) | -0.4 % | -0.8 % |
| BD-rate x264 Main medium vs golden CABAC (negative = x264 smaller) | -6.6 % | -9.8 % |

x264 options: common `cabac=1:ipratio=1.0:pbratio=1.0:psy=0:aq-mode=0:threads=1:sliced-threads=0:scenecut=0:bframes=0:ref=1:weightp=0:8x8dct=0`; per variant: **x264 Main, our tools**: preset `medium` `:me=dia:merange=8:subme=0:trellis=0:partitions=none:no-fast-pskip=0`; **x264 Main medium**: preset `medium` `(none)`

![RD](rd_cabac.png)
