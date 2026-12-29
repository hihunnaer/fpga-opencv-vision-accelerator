# RD comparison: golden encoder vs libx264 (all-intra, fixed QP)

Images (640x480, centre-cropped/box-scaled by golden/testimages.py, 4:2:0): camera, astronaut, coffee, chelsea, rocket, china, flower, brick.  QPs: [16, 20, 24, 28, 32, 36, 40, 44].  Runtime 237 s on 4 processes.

Golden reconstruction == FFmpeg decode of the golden stream for every point: **True**.

Rate counts slice NAL units only (SPS/PPS/SEI excluded for every encoder).  PSNR is measured on the FFmpeg decode against the 4:2:0 source; PSNR-YUV pools the squared error of all Y,U,V samples.

![RD curves](rd_curve.png)

## Encoders and exact options

- **golden**: golden/h264_golden.py -- Intra16x16 only (V/H/DC/Plane by SAD), chroma DC/H/V/Plane by SAD, flat quantiser with rounding offset 1/3 (f = 2^qbits/3), CAVLC, deblocking on, no RDO.
- **golden no-deblock**: the same with disable_deblocking_filter_idc = 1 (the v1.0 design).
- **golden I4**: golden + Intra4x4 (9 modes per 4x4 block, cost = SAD + lambda(QP) x mode bits, MB-level I4/I16 choice by cost; golden/intra4x4.py), deblocking on.
- all x264 variants: PyAV `libx264`, `profile=Baseline`, `gop_size=1`, `thread_count=1`, `qp=<QP>`, x264-params `keyint=1:min-keyint=1:scenecut=0:ipratio=1.0:psy=0:aq-mode=0:threads=1:sliced-threads=0` + variant extras below.  x264 reports (from its SEI):
  - **x264 ultrafast**: preset `ultrafast`, extra `(none)`  
    `cabac=0 ref=1 deblock=0:0:0 analyse=0:0 me=dia subme=0 psy=0 mixed_ref=0 me_range=16 chroma_me=1 trellis=0 8x8dct=0 cqm=0 deadzone=21,11 fast_pskip=1 chroma_qp_offset=0 threads=1 lookahead_threads=1 sliced_threads=0 nr=0 decimate=1 interlaced=0 bluray_compat=0 constrained_intra=0 bframes=0 weightp=0 keyint=1 keyint_min=1 scenecut=0 intra_refresh=0 rc=cqp mbtree=0 qp=16 ip_ratio=1.00 aq=0`
  - **x264 I16-only RDO+trellis**: preset `ultrafast`, extra `:subme=7:trellis=1:me=hex`  
    `cabac=0 ref=1 deblock=0:0:0 analyse=0:0 me=hex subme=7 psy=0 mixed_ref=0 me_range=16 chroma_me=1 trellis=1 8x8dct=0 cqm=0 deadzone=21,11 fast_pskip=1 chroma_qp_offset=0 threads=1 lookahead_threads=1 sliced_threads=0 nr=0 decimate=1 interlaced=0 bluray_compat=0 constrained_intra=0 bframes=0 weightp=0 keyint=1 keyint_min=1 scenecut=0 intra_refresh=0 rc=cqp mbtree=0 qp=16 ip_ratio=1.00 aq=0`
  - **x264 medium nodb**: preset `medium`, extra `:no-deblock=1`  
    `cabac=0 ref=1 deblock=0:0:0 analyse=0x1:0x111 me=hex subme=7 psy=0 mixed_ref=0 me_range=16 chroma_me=1 trellis=1 8x8dct=0 cqm=0 deadzone=21,11 fast_pskip=1 chroma_qp_offset=0 threads=1 lookahead_threads=1 sliced_threads=0 nr=0 decimate=1 interlaced=0 bluray_compat=0 constrained_intra=0 bframes=0 weightp=0 keyint=1 keyint_min=1 scenecut=0 intra_refresh=0 rc=cqp mbtree=0 qp=16 ip_ratio=1.00 aq=0`
  - **x264 medium**: preset `medium`, extra `(none)`  
    `cabac=0 ref=1 deblock=1:0:0 analyse=0x1:0x111 me=hex subme=7 psy=0 mixed_ref=0 me_range=16 chroma_me=1 trellis=1 8x8dct=0 cqm=0 deadzone=21,11 fast_pskip=1 chroma_qp_offset=0 threads=1 lookahead_threads=1 sliced_threads=0 nr=0 decimate=1 interlaced=0 bluray_compat=0 constrained_intra=0 bframes=0 weightp=0 keyint=1 keyint_min=1 scenecut=0 intra_refresh=0 rc=cqp mbtree=0 qp=16 ip_ratio=1.00 aq=0`

## Average over images, per QP

| QP | golden bpp | golden PSNR-Y | golden PSNR-YUV | golden no-deblock bpp | golden no-deblock PSNR-Y | golden no-deblock PSNR-YUV | golden I4 bpp | golden I4 PSNR-Y | golden I4 PSNR-YUV | x264 ultrafast bpp | x264 ultrafast PSNR-Y | x264 ultrafast PSNR-YUV | x264 I16-only RDO+trellis bpp | x264 I16-only RDO+trellis PSNR-Y | x264 I16-only RDO+trellis PSNR-YUV | x264 medium nodb bpp | x264 medium nodb PSNR-Y | x264 medium nodb PSNR-YUV | x264 medium bpp | x264 medium PSNR-Y | x264 medium PSNR-YUV |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 16 | 2.175 | 47.37 | 48.05 | 2.175 | 47.40 | 48.07 | 2.013 | 47.42 | 48.09 | 2.173 | 47.40 | 48.08 | 2.153 | 47.80 | 48.44 | 1.981 | 47.85 | 48.49 | 1.981 | 47.79 | 48.44 |
| 20 | 1.606 | 44.34 | 45.15 | 1.606 | 44.33 | 45.12 | 1.471 | 44.33 | 45.15 | 1.608 | 44.36 | 45.15 | 1.588 | 44.70 | 45.45 | 1.439 | 44.66 | 45.42 | 1.439 | 44.63 | 45.44 |
| 24 | 1.167 | 41.41 | 42.31 | 1.167 | 41.26 | 42.13 | 1.061 | 41.40 | 42.30 | 1.154 | 41.12 | 41.99 | 1.156 | 41.59 | 42.44 | 1.033 | 41.57 | 42.42 | 1.033 | 41.65 | 42.55 |
| 28 | 0.839 | 38.58 | 39.58 | 0.839 | 38.38 | 39.34 | 0.754 | 38.57 | 39.57 | 0.834 | 38.33 | 39.30 | 0.823 | 38.58 | 39.53 | 0.724 | 38.59 | 39.54 | 0.724 | 38.68 | 39.69 |
| 32 | 0.576 | 35.69 | 36.87 | 0.576 | 35.36 | 36.52 | 0.513 | 35.68 | 36.86 | 0.570 | 35.30 | 36.46 | 0.560 | 35.49 | 36.63 | 0.487 | 35.55 | 36.68 | 0.487 | 35.75 | 36.93 |
| 36 | 0.375 | 33.04 | 34.34 | 0.375 | 32.61 | 33.89 | 0.334 | 33.06 | 34.35 | 0.370 | 32.56 | 33.84 | 0.363 | 32.68 | 33.96 | 0.313 | 32.79 | 34.06 | 0.313 | 33.07 | 34.37 |
| 40 | 0.240 | 30.63 | 32.05 | 0.240 | 30.17 | 31.58 | 0.216 | 30.70 | 32.11 | 0.236 | 30.14 | 31.54 | 0.228 | 30.18 | 31.59 | 0.198 | 30.35 | 31.75 | 0.198 | 30.70 | 32.12 |
| 44 | 0.148 | 28.44 | 29.97 | 0.148 | 27.90 | 29.43 | 0.138 | 28.52 | 30.05 | 0.145 | 27.86 | 29.38 | 0.142 | 27.95 | 29.47 | 0.127 | 28.17 | 29.68 | 0.127 | 28.62 | 30.14 |

kbit per frame (average): 

| QP | golden | golden no-deblock | golden I4 | x264 ultrafast | x264 I16-only RDO+trellis | x264 medium nodb | x264 medium |
|---|---|---|---|---|---|---|---|
| 16 | 668.2 | 668.2 | 618.5 | 667.7 | 661.4 | 608.6 | 608.6 |
| 20 | 493.4 | 493.4 | 451.8 | 493.8 | 487.9 | 441.9 | 441.9 |
| 24 | 358.4 | 358.4 | 325.9 | 354.6 | 355.2 | 317.5 | 317.5 |
| 28 | 257.8 | 257.8 | 231.6 | 256.2 | 252.8 | 222.3 | 222.3 |
| 32 | 176.8 | 176.8 | 157.5 | 175.0 | 172.1 | 149.6 | 149.6 |
| 36 | 115.1 | 115.1 | 102.7 | 113.8 | 111.5 | 96.1 | 96.1 |
| 40 | 73.6 | 73.6 | 66.5 | 72.4 | 70.1 | 60.9 | 60.9 |
| 44 | 45.5 | 45.5 | 42.5 | 44.5 | 43.7 | 39.1 | 39.1 |

## Bjontegaard summary (PSNR-Y, per image then averaged)

Positive BD-rate = golden needs that many % more bits than the anchor for the same PSNR-Y; BD-PSNR = golden PSNR minus anchor PSNR at equal rate.

| anchor | BD-rate golden vs anchor | BD-PSNR | per image BD-rate % |
|---|---|---|---|
| golden no-deblock | -3.8 % | +0.28 dB | camera -2.5, astronaut -5.2, coffee -2.3, chelsea -2.5, rocket -2.7, china -0.4, flower -6.1, brick -8.5 |
| golden I4 | +12.6 % | -0.84 dB | camera +14.1, astronaut +21.1, coffee +10.2, chelsea +1.5, rocket +7.8, china +4.1, flower +12.4, brick +29.7 |
| x264 ultrafast | -3.6 % | +0.27 dB | camera -2.6, astronaut -5.1, coffee -2.1, chelsea -2.0, rocket -2.2, china -0.4, flower -5.7, brick -8.5 |
| x264 I16-only RDO+trellis | +0.7 % | -0.05 dB | camera +2.3, astronaut -0.7, coffee +2.6, chelsea +1.5, rocket +2.4, china +4.7, flower -1.8, brick -5.2 |
| x264 medium nodb | +17.0 % | -1.12 dB | camera +19.9, astronaut +23.6, coffee +15.7, chelsea +10.1, rocket +12.5, china +10.3, flower +15.8, brick +28.3 |
| x264 medium | +20.1 % | -1.28 dB | camera +21.0, astronaut +28.0, coffee +16.9, chelsea +12.3, rocket +14.3, china +10.4, flower +21.7, brick +36.5 |

## Intra4x4 (Stretch 2)

Share of MBs coded I_NxN by golden I4 over all points: 60.3 %.  Negative BD-rate = golden I4 needs fewer bits than the anchor at the same PSNR-Y.

| anchor | BD-rate golden I4 vs anchor | BD-PSNR | per image BD-rate % |
|---|---|---|---|
| golden | -10.7 % | +0.84 dB | camera -12.4, astronaut -17.4, coffee -9.3, chelsea -1.5, rocket -7.3, china -4.0, flower -11.0, brick -22.9 |
| x264 ultrafast | -13.7 % | +1.12 dB | camera -14.6, astronaut -21.5, coffee -11.1, chelsea -3.5, rocket -9.3, china -4.3, flower -16.0, brick -29.5 |
| x264 I16-only RDO+trellis | -9.9 % | +0.81 dB | camera -10.3, astronaut -17.9, coffee -6.9, chelsea -0.0, rocket -5.1, china +0.6, flower -12.5, brick -26.9 |
| x264 medium | +6.7 % | -0.45 dB | camera +6.1, astronaut +5.7, coffee +6.0, chelsea +10.4, rocket +6.0, china +6.0, flower +8.3, brick +5.0 |

Golden I_PCM MBs in these runs: 0.

## Where the gap comes from

The x264 variants are ordered so that each step adds one coding tool on top of the previous one (BD-rate of golden against each anchor in brackets):

1. **x264 ultrafast** [-3.6 %] -- like golden: Intra16x16 only (`analyse=0:0`), no deblocking, `subme=0` (no RDO), `trellis=0`.  The curves are practically identical; at equal QP the rates agree within ~1-2 %, which also confirms that both use the same QP scale (needs `ipratio=1.0`, see above) and similar dead-zone rounding.  Residual differences: x264 picks the 16x16 mode by SATD rather than SAD and decimates nearly-empty blocks.
2. **x264 I16-only RDO+trellis** [+0.7 %] -- same tools, plus RD-optimised mode decision (`subme=7`) and trellis quantisation (`trellis=1`).  This is what golden loses from SAD-only decisions and a fixed rounding offset (no trellis / adaptive deadzone).  (x264 `partitions=none` does not disable Intra4x4 -- it only affects inter analysis -- so this variant is built on the ultrafast preset.)
3. **x264 medium nodb** [+17.0 %] -- adds Intra4x4 prediction (9 directional modes per 4x4 block, RD-chosen).  By far the largest single tool for intra coding of detailed natural content (brick, astronaut, flower gain most); implemented as golden I4 (see the Intra4x4 table above; SAD-based, no RDO).
4. **x264 medium** [+20.1 %] -- adds the deblocking filter (golden also has it since v1.1).  In an all-intra stream deblocking does not change the bitstream size (intra prediction uses unfiltered samples), only the output picture: PSNR-Y improves by a few tenths of a dB at high QP and is ~0.05 dB worse at QP 16-20.  Subjectively, blocking at QP >= 36 is the most visible difference.

Summary of what the golden/RTL still lacks: RDO mode decision (SAD + a simple mode-bit term only), trellis / adaptive deadzone quantisation, Intra8x8 (High profile) and adaptive QP.  These are deliberate area/throughput trade-offs of the hardware design, not bitstream-conformance issues: every golden point above decodes bit-exactly in FFmpeg.
