# Throughput (Verilator, no back-pressure, deblocking on)

| size | QP | Intra4x4 (CTRL[3]) | MBs | cycles | cycles/MB |
|---|---|---|---|---|---|
| 640x480 x2 | 28 | off | 2400 | 2158891 | 899.5 |
| 1280x720 x2 | 28 | off | 7200 | 6464231 | 897.8 |
| 640x480 x2 | 16 | off | 2400 | 2162485 | 901.0 |
| 640x480 x2 | 28 | on | 2400 | 2799074 | 1166.3 |
| 1280x720 x2 | 28 | on | 7200 | 9690874 | 1346.0 |
| 640x480 x2 | 16 | on | 2400 | 2740056 | 1141.7 |

I16 only, at 50.0 MHz with 901 cycles/MB: 720p (3600 MB) = 15.4 fps, 1080p (8160 MB, 1920x1088 coded) = 6.8 fps

Intra4x4 on, at 50.0 MHz with 1346 cycles/MB: 720p (3600 MB) = 10.3 fps, 1080p (8160 MB, 1920x1088 coded) = 4.6 fps

I16 only, at 50.1 MHz with 901 cycles/MB: 720p (3600 MB) = 15.4 fps, 1080p (8160 MB, 1920x1088 coded) = 6.8 fps

Intra4x4 on, at 50.1 MHz with 1346 cycles/MB: 720p (3600 MB) = 10.3 fps, 1080p (8160 MB, 1920x1088 coded) = 4.6 fps

P pictures (IDR + 7 P, 176x144 pan, ME full search +-8): 5112 cycles/MB on average -> 99 fps at 50 MHz, 4992 bytes for 8 pictures, 8 pictures decoded by FFmpeg

## CABAC (CTRL[6], Intra4x4 on, deblocking on; bins = golden bin count, RTL stream == golden)

| content | QP | MBs | cycles/MB | bins/MB | bins per clock (whole encoder) | FFmpeg pictures |
|---|---|---|---|---|---|---|
| photos 320x240 x2 | 16 | 600 | 1393.4 | 914.0 | 0.656 | 2 |
| photos 320x240 x2 | 28 | 600 | 986.0 | 298.9 | 0.303 | 2 |
| photos 320x240 x2 | 40 | 600 | 1099.3 | 80.8 | 0.074 | 2 |
| IDR + 7 P pan 176x144 x8 | 28 | 792 | 5127.9 | 50.8 | 0.010 | 8 |

The arithmetic engine takes 1 bin per clock (decision, bypass, terminate); the binarizer adds 4-6 idle cycles per coded 4x4 block (coefficient load).  Stage B (entropy coding) runs in parallel with stage A (prediction / transform), so cycles/MB = max(stage A, stage B).
