# v2.1 study: cabac_init_idc choice for P pictures (slices of 1 MB row(s))

Golden encoder, 4 QCIF sequences x QP 18, 22, 26, 30, 34, 38, 42, IDR + 11 P each; bytes of the P slice NAL units (the decisions and the reconstruction do not depend on the idc).

| policy | P bytes | vs idc 0 |
|---|---|---|
| idc 0 | 220368 | +0.00 % |
| idc 1 | 227188 | +3.09 % |
| idc 2 | 224723 | +1.98 % |
| oracle | 218001 | -1.07 % |
| prev | 218317 | -0.93 % |

Best idc per picture: idc 0 248x, idc 1 0x, idc 2 60x.

| sequence | QP | idc 0 | idc 1 | idc 2 | oracle | prev |
|---|---|---|---|---|---|---|
| pan:astronaut | 18 | 13954 | 14239 | 14941 | 13954 | 13954 |
| pan:astronaut | 22 | 9192 | 9387 | 9871 | 9192 | 9192 |
| pan:astronaut | 26 | 6020 | 6204 | 6468 | 6020 | 6020 |
| pan:astronaut | 30 | 4506 | 4689 | 4798 | 4506 | 4506 |
| pan:astronaut | 34 | 3465 | 3687 | 3694 | 3465 | 3465 |
| pan:astronaut | 38 | 2770 | 3034 | 2944 | 2770 | 2770 |
| pan:astronaut | 42 | 2520 | 2765 | 2644 | 2520 | 2520 |
| pan:coffee | 18 | 15817 | 15970 | 16254 | 15817 | 15817 |
| pan:coffee | 22 | 10428 | 10545 | 10792 | 10428 | 10428 |
| pan:coffee | 26 | 6655 | 6776 | 6967 | 6655 | 6655 |
| pan:coffee | 30 | 4844 | 5001 | 5087 | 4844 | 4844 |
| pan:coffee | 34 | 3672 | 3869 | 3910 | 3672 | 3672 |
| pan:coffee | 38 | 3049 | 3278 | 3214 | 3049 | 3049 |
| pan:coffee | 42 | 2703 | 2926 | 2807 | 2703 | 2703 |
| pan:camera | 18 | 8989 | 9144 | 9394 | 8989 | 8989 |
| pan:camera | 22 | 7223 | 7384 | 7576 | 7223 | 7223 |
| pan:camera | 26 | 5600 | 5782 | 5948 | 5600 | 5600 |
| pan:camera | 30 | 4363 | 4544 | 4618 | 4363 | 4363 |
| pan:camera | 34 | 3416 | 3638 | 3633 | 3416 | 3416 |
| pan:camera | 38 | 2838 | 3079 | 2999 | 2838 | 2838 |
| pan:camera | 42 | 2441 | 2668 | 2546 | 2441 | 2441 |
| moving | 18 | 23976 | 24192 | 23123 | 23123 | 23194 |
| moving | 22 | 19780 | 20037 | 18990 | 18990 | 19069 |
| moving | 26 | 15226 | 15610 | 14832 | 14832 | 14877 |
| moving | 30 | 12003 | 12423 | 11784 | 11784 | 11833 |
| moving | 34 | 9515 | 10016 | 9517 | 9467 | 9507 |
| moving | 38 | 8148 | 8617 | 8120 | 8106 | 8123 |
| moving | 42 | 7255 | 7684 | 7252 | 7234 | 7249 |
