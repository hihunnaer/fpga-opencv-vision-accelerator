# v4.1 P3 / P4: encoder RTL with PROGRESSIVE == Pillow progressive=True

* 120 frames (gray / 4:4:4 / 4:2:0, q 1..100, 1x1 .. 320x240, <= 1800 blocks), random TVALID gaps and TREADY profiles: **120/120 byte-exact** (golden == Pillow on the same frames: 120/120)
* directed: too_big_refused_then_exact ok, prog_then_baseline ok
* stress (large-buffer simulation build): ramp 512x512 gray q98 (early EOBRUN): exact (early 4, forced 0); flat 77 2048x1024 gray q75 (EOBRUN 0x7FFF): exact (early 0, forced 4)

## P4: cycles, coefficient-buffer traffic, size

Buffer: 1800 blocks x 64 x 12 bit = 1350 kbit on chip (EBR).

| frame | mode | q | blocks | cycles | cycles/px | buffer writes | buffer reads | progressive B | baseline opt B | vs baseline opt |
|---|---|---|---|---|---|---|---|---|---|---|
| ramp 320x240 | 420 | 50 | 1800 | 1538552 | 20.0 | 115200 | 610200 | 2362 | 2125 | +11.2 % |
| flat_rand 200x150 | 444 | 1 | 1425 | 1025173 | 34.2 | 91200 | 423225 | 891 | 641 | +39.0 % |
| coffee 200x150 | 444 | 50 | 1425 | 1053742 | 35.1 | 91200 | 423225 | 4450 | 4101 | +8.5 % |
| chelsea 320x240 | gray | 1 | 1200 | 1097344 | 14.3 | 76800 | 457200 | 832 | 670 | +24.2 % |
| coffee 160x120 | 444 | 25 | 900 | 656464 | 34.2 | 57600 | 267300 | 1456 | 1191 | +22.3 % |
| camera 200x150 | 420 | 7 | 780 | 634542 | 21.2 | 49920 | 247410 | 1066 | 763 | +39.7 % |
| - 512x512 | gray | 98 | 4096 | 3842591 | 14.7 | 262144 | 1560576 | 18234 | 18115 | +0.7 % |
| - 2048x1024 | gray | 75 | 32768 | 29543281 | 14.1 | 2097152 | 12484608 | 12584 | 8352 | +50.7 % |

All 120 frames: progressive 109224 B vs baseline optimized 85338 B (+28.0 %).

Overall: **PASS** (175.3 s)
