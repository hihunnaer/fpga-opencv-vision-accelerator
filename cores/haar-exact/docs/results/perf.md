# G4 performance (320x240, scaleFactor 1.1, 30 natural frames + 6 stress frames, clock 50.0 MHz)

| NENG | NCOPY | exact | cycles mean (natural) | p95 | max natural | max incl. stress | fps mean | fps worst natural | fps worst incl. stress | LUT4 | EBR | engine util | band-write stall / busy |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | yes | 14812377 | 30763901 | 33096012 | 50024927 | 3.4 | 1.5 | 1.0 | 14952 | 104 | 0.97 | 0.020 |
| 1 | 2 | yes | 8403615 | 16889336 | 18121496 | 26916237 | 5.9 | 2.8 | 1.9 | 15197 | 115 | 0.95 | 0.036 |
| 2 | 2 | yes | 4715763 | 8870823 | 9461232 | 13828948 | 10.6 | 5.3 | 3.6 | 17801 | 137 | 0.92 | 0.065 |
| 4 | 1 | yes | 4409831 | 8384914 | 8916845 | 13078927 | 11.3 | 5.6 | 3.8 | 22456 | 137 | 0.91 | 0.070 |
| 4 | 2 | yes | 2718749 | 4793093 | 5073591 | 7232421 | 18.4 | 9.9 | 6.9 | 23758 | 181 | 0.85 | 0.116 |

OpenCV 4.14 detectMultiScale on this container CPU (best of 5 per frame, same frames): 1 thread median 26.7 ms (max 90.2), 4 threads median 9.3 ms (max 28.4).
