# Host T_DET policy: 2*h0 floor (added after the gate freeze)

**Change.** `T_DET = max(ceil(K_DET * sqrt(bg_bin * sum(h^2))), 2*h0)` with K_DET = 10, where it was
`ceil(K_DET * sqrt(bg_bin * sum(h^2)))` before. The change touches docs/spec.md §2 (host policy sentence),
sim/photons.py `t_det()` and sim/params.yaml. The data was regenerated with `make data`.
The 2*h0 floor (510 with the default taps) is there because the Gaussian sqrt term means nothing at very low
counts. At 10 shots / ambient 0.5 the sqrt term is 238, which is below h0 = 255, so a lone photon was "valid".

**When it applies.** The floor binds only when the sqrt term is below 510:
* emerge 10 shots (238 -> 510) and 30 shots (412 -> 510)
* headline/bulk at ambient 0.05 with 200 shots (336 -> 510)
* multiframe frames at ambient 0.05 / 200 shots (where T_DET is not overridden)

No 1000-shot scene operating point changes (ambient 0.05: 752, 0.5: 2376, 2: 4751).

**Frozen gates unchanged.** reports/quality_gates.json was **not** re-frozen. Its rule and thresholds
stand as committed in "Freeze quality gates". The gate population is headline+bulk, 1000 shots, SBR >= 0.3.
Its golden metrics after regeneration, checked against the frozen values:

| metric | frozen | after floor |
|---|---|---|
| pixels | 44,660 | 44,660 |
| outlier rate | 0.0 % | 0.0 % |
| inlier MAE [bin] | 0.1603 | 0.1603 |
| inlier bias [bin] | -0.1041 | -0.1041 |
| valid rate | 100 % | 100 % |

The event data is unchanged (T_DET only changes the .regs and the valid bit), so depth and outlier numbers are
identical everywhere. Note: data/manifest.json is byte-identical too, so `manifest_sha256` in the gates file
still matches. `params_sha256` differs, because the comments in params.yaml changed.

**Effect on the low-shot set (`emerge`, headline scene 0, ambient 0.5):**

| shots | T_DET before -> after | valid before -> after | outliers among valid, before -> after | outlier rate (all px) |
|---|---|---|---|---|
| 10 | 238 -> 510 | 99.6 % -> 18.2 % | 59.7 % -> 0.0 % | 59.9 % |
| 30 | 412 -> 510 | 49.7 % -> 43.5 % | 7.0 % -> 0.5 % | 47.9 % |
| 100 | 752 (unchanged) | 56.8 % | 0.6 % | 36.4 % |
| 300 / 1000 | unchanged | 64.2 % / 68.0 % | 0.0 % | 31.1 % / 27.2 % |

Headline + bulk at ambient 0.05, 200 shots: the valid rate goes from 86.1 % to 78.0 %. Outliers among valid
pixels per SBR bin go from 45.2 % to 7.3 % in [0.03, 0.1), from 12.0 % to 0.65 % in [0.1, 0.3) and from
1.6 % to 0.06 % in [0.3, 1).
