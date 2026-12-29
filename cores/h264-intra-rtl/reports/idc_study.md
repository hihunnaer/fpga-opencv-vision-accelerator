# v2.1 study: cabac_init_idc choice for P pictures

Golden encoder, 4 QCIF sequences x QP 18, 22, 26, 30, 34, 38, 42, IDR + 11 P each; bytes of the P slice NAL units (the decisions and the reconstruction do not depend on the idc).

| policy | P bytes | vs idc 0 |
|---|---|---|
| idc 0 | 163553 | +0.00 % |
| idc 1 | 164883 | +0.81 % |
| idc 2 | 165174 | +0.99 % |
| oracle | 163135 | -0.26 % |
| prev | 163211 | -0.21 % |

Best idc per picture: idc 0 245x, idc 1 9x, idc 2 54x.

| sequence | QP | idc 0 | idc 1 | idc 2 | oracle | prev |
|---|---|---|---|---|---|---|
| pan:astronaut | 18 | 11874 | 11928 | 12112 | 11874 | 11874 |
| pan:astronaut | 22 | 7342 | 7381 | 7567 | 7342 | 7342 |
| pan:astronaut | 26 | 4455 | 4494 | 4633 | 4455 | 4455 |
| pan:astronaut | 30 | 2966 | 3008 | 3095 | 2966 | 2966 |
| pan:astronaut | 34 | 1996 | 2043 | 2100 | 1996 | 1996 |
| pan:astronaut | 38 | 1295 | 1344 | 1364 | 1295 | 1295 |
| pan:astronaut | 42 | 868 | 913 | 913 | 868 | 868 |
| pan:coffee | 18 | 13899 | 13917 | 13948 | 13897 | 13900 |
| pan:coffee | 22 | 8747 | 8751 | 8819 | 8743 | 8746 |
| pan:coffee | 26 | 5133 | 5132 | 5221 | 5127 | 5133 |
| pan:coffee | 30 | 3319 | 3336 | 3402 | 3319 | 3319 |
| pan:coffee | 34 | 2200 | 2220 | 2279 | 2200 | 2200 |
| pan:coffee | 38 | 1608 | 1632 | 1652 | 1608 | 1608 |
| pan:coffee | 42 | 1247 | 1284 | 1270 | 1246 | 1250 |
| pan:camera | 18 | 7357 | 7384 | 7460 | 7357 | 7357 |
| pan:camera | 22 | 5716 | 5740 | 5814 | 5716 | 5716 |
| pan:camera | 26 | 4184 | 4212 | 4283 | 4184 | 4184 |
| pan:camera | 30 | 2881 | 2920 | 2971 | 2881 | 2881 |
| pan:camera | 34 | 1917 | 1955 | 1990 | 1917 | 1917 |
| pan:camera | 38 | 1331 | 1364 | 1385 | 1331 | 1331 |
| pan:camera | 42 | 962 | 1003 | 994 | 962 | 962 |
| moving | 18 | 19462 | 19512 | 19317 | 19317 | 19327 |
| moving | 22 | 15455 | 15522 | 15334 | 15334 | 15348 |
| moving | 26 | 11850 | 11945 | 11771 | 11771 | 11782 |
| moving | 30 | 8821 | 8928 | 8784 | 8784 | 8787 |
| moving | 34 | 6651 | 6777 | 6658 | 6641 | 6647 |
| moving | 38 | 5429 | 5547 | 5437 | 5421 | 5434 |
| moving | 42 | 4588 | 4691 | 4601 | 4583 | 4586 |
