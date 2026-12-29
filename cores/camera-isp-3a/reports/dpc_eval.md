# DPC evaluation (golden twin)

## Recall on injected synthetic defects

27 noisy synthetic frames, 6605 injected defects (0.05 %, half hot = 0.8-1.0 x full scale, half dead = 0..BL, positions from the frame's `_gt.npz`). False-correction rate = fires on non-defect pixels / non-defect pixels.

| DPC_T | recall (all) | recall hot | recall dead | false corrections | false-correction rate | rate excl. zone plates |
|---|---|---|---|---|---|---|
| 64 | 0.8285 | 0.9781 | 0.6754 | 274767 | 2.08e-02 | 5.03e-03 |
| 128 | 0.7531 | 0.9704 | 0.5309 | 187696 | 1.42e-02 | 1.83e-03 |
| 256 | 0.6892 | 0.9524 | 0.4201 | 122636 | 9.30e-03 | 6.27e-04 |
| 512 | 0.6091 | 0.9227 | 0.2884 | 67285 | 5.10e-03 | 1.50e-04 |
| 1024 | 0.5134 | 0.8604 | 0.1586 | 21670 | 1.64e-03 | 1.72e-05 |

Dead pixels are only detectable where the scene is brighter than DPC_T above the surrounding same-colour minimum: a dead pixel in a dark region (or a low-gain R/B site) is indistinguishable from the scene, so dead recall is structurally lower than hot recall. Most false corrections at low T are genuine scene detail (edges, zone-plate rings, noise) that the same-colour max/min test cannot tell from a defect; the zone plates (4.8 % of pixels fire at T=256, near-Nyquist rings alias on the 2-pixel same-colour grid) dominate the total. Flat scenes (ColorChecker, ramps, slanted edge) have zero false corrections at T=256.

## Fire count vs DPC_T on real full-frame captures (2592x1536, BLC 200)

| DPC_T | ColorChecker clean | ColorChecker ISO100 + 100 DPs | ColorChecker ISO2500 |
|---|---|---|---|
| 32 | 74037 | 75456 | 446358 |
| 48 | 20526 | 21111 | 322215 |
| 64 | 5191 | 5388 | 232314 |
| 96 | 243 | 338 | 120411 |
| 128 | 25 | 118 | 61710 |
| 192 | 2 | 94 | 15180 |
| 256 | 2 | 92 | 3373 |
| 384 | 2 | 84 | 148 |
| 512 | 1 | 76 | 18 |
| 768 | 0 | 70 | 12 |
| 1024 | 0 | 60 | 7 |

Ordering clean < ISO100-100DPs < ISO2500 holds at 8/11 thresholds (T = [32, 48, 64, 96, 128, 192, 256, 384]). Above T=384 the ISO2500 noise tail drops below the 60-90 real defects of the '100 DPs' capture, so the ordering inverts there, as expected.

Note on the T=256 '100 DPs' count: an earlier probe saw ~101 fires because it ran DPC on the raw value minus 200 *without* the BLC clamp. With the spec's `max(x - BL, 0)`, the 49 pixels below black (dead pixels at 1..199) become 0, and 9 of them no longer exceed min8 - T; the golden gives 92 (101 reproduced exactly without the clamp).

Before/after figure: `docs/img/dpc_before_after.png` (pixels [(703, 1259), (1210, 874), (1323, 730), (705, 2168)]).

_Runtime: 8.7 s_
