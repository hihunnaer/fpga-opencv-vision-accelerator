# Stretch item 2: other OpenCV cascades (alt, alt2, eye) — golden model only

Status: **golden model done and verified; RTL unchanged** (it stays fixed to the 24x24
`haarcascade_frontalface_default.xml`). Reproduce with `make stretch_cascades` (not part of `make all`;
about 33 min plus 3.5 min for the vnf range scan, one process). Reports: `build/reports/stretch_cascades.{json,md}`
and `build/reports/stretch_vnf_range.json`.

## What was added

* `golden/haarexact/tree.py` — new module: loader for tree weak classifiers (`internalNodes` = 4 numbers per
  node, `leafValues` = nodeCount+1), `TreeCascade.eval_stage`, and `write_xml` for custom tree cascades.
* `golden/haarexact/detect.py` — one additive hook: `eval_stage` hands off to `casc.eval_stage` when the
  cascade object has one. Stump cascades (`cascade.Cascade`) have no such method, so the default-cascade
  path is unchanged (`tests/test_hwmodel.py` and `scripts/quick_check.py` still pass).
* The stump model (`cascade.load` + `detect`) already handles any window size. The window size, the
  normrect `(1,1,W-2,H-2)` and the scale table all come from the XML. alt and eye use it as is.
* `tests/stretch_cascades.py`, `tests/stretch_vnf_range.py`, `mk/stretch.mk`.

## Results (OpenCV 4.14.0, single thread, lists compared in order)

100 images per size (320x240 and 640x480), strided over the 300-image G1 dataset. Raw windows are compared
with `detectMultiScale(img, 1.1, 0)` and final boxes with `detectMultiScale(img)`.

| cascade | window | model | images | raw windows compared | raw mismatches | final boxes compared | final mismatches |
|---|---|---|---|---|---|---|---|
| haarcascade_frontalface_alt.xml | 20x20 | stumps | 200 | 5531 | 0 | 242 | 0 |
| haarcascade_frontalface_alt2.xml | 20x20 | 2-node trees | 200 | 6434 | 0 | 255 | 0 |
| haarcascade_eye.xml in face crops | 20x20 | stumps | 61 crops (26–342 px) | 7342 | 0 | 101 | 0 |

The eye crops are the ROIs of the final boxes from the golden default cascade on 35 images; those boxes equal
OpenCV's on all 35 images. 44 of the 61 crops contain at least one final eye box.

### Variance gate for the 20x20 cascades (normrect area 18·18 = 324)

* The OpenCV rule `nf > 0 && 324*(double)(float)(1/sqrt((double)nf)) < 0.1` is exactly the integer rule
  **nf > 10 497 600 = 324²·100 = 3240²**. This was checked for every nf in [1, 1 706 516 100], the largest
  possible nf (162²·255²), with 0 differences.
  Here the 324²·100 rule is exact with no reachability argument needed. For the 24×24 cascade the float rule
  is `nf > 23 425 601`, and the RTL's 23 425 600 is correct there only because 23 425 601 is unreachable.
* nf = 10 497 600 is reachable (and rejected); nf = 10 497 601 is not reachable (it would need S² ≡ 3 mod 4).
  The reachable nf near the threshold are 10 497 596, 10 497 600, 10 497 608 and 10 497 611.
* 179 designed 20×20 windows with exact nf (139 distinct values: every reachable nf within ±60 of the
  threshold, plus a ±3000 sweep) were run through an accept-all 20×20 cascade: 0 mismatches. A 640×480 mosaic
  of these windows (394 961 raw windows, golden vs OpenCV) also gave 0 mismatches. The negative controls
  (`nf > 0`, `std >= 10`, the 24×24 threshold) all mismatch.

### Tree rule (determined black-box)

> Per weak classifier, start at node 0. Compute `value = (float)(weighted integer rect sum * vnf)` in
> float32, exactly as for stumps. Then `next = value < threshold ? left : right` (strict `<`). If
> **next > 0**, continue at node `next`; nodes may appear in any order. If **next <= 0**, stop and output
> **leafValues[-next]**. The leaf is added to the double stage sum in XML order, and the stage rejects if
> `sum < (float)(stageThreshold - 1e-5f)`. A stump `0 -1 f t` is the special case left → leaf 0,
> right → leaf 1.
> alt2 uses both 2-node shapes: `0 1 f0 t0 -1 -2 f1 t1` (581 trees: `<t0` → leaf0, else node 1) and
> `1 0 f0 t0 -1 -2 f1 t1` (466 trees: `<t0` → node 1, else leaf0); node 1 sends `<t1` → leaf1, else leaf2.

How it was determined: stage 0 is an always-pass stump, and stage 1 holds 24 trees whose leaves are base-4
digits (`leaf i of tree j = i·4^j`). `detectMultiScale3(..., outputRejectLevels=true)` then reports every
variance-passing window, and its levelWeight spells out exactly which leaf each tree chose.

| experiment | trees | windows | leaf decisions | mismatches |
|---|---|---|---|---|
| all 1047 real alt2 trees (real thresholds and topology), 6 images | 1047 | 29 102 700 | 692 511 975 | 0 |
| random topologies, 1–4 nodes, random node and leaf numbering, 212 forced ties (threshold = exact float32 value of a real window) | 160 | 1 084 467 | 17 351 472 | 0 |

The negative controls all produce mismatches:

| control | real alt2 trees | random topologies |
|---|---|---|
| `<=` instead of `<` | 11 | 32 644 |
| left/right swapped | 692 511 975 | 17 351 472 |
| leaf array reversed | 475 901 817 | 14 901 883 |
| value in double (no float32 rounding) | 4 | 60 |

## What the RTL would need (not implemented; `rtl/` unchanged)

| item | default (today) | alt / alt2 / eye |
|---|---|---|
| window / normrect | 24×24 / (1,1,22,22), area 484 | 20×20 / (1,1,18,18), area 324 |
| producer box filter | 22-row column sums, 22-column window, `484*sqsum - sum^2` | 18 / 18, `324*sqsum - sum^2`; window-valid tests `dx>=23`, `wx0+24<=sw`, top `-24` become 19 / 20 / `-20` |
| gate | `NF_THR = 23425600` (float rule: > 23425601) | **`NF_THR = 10497600`** (exactly the float rule) |
| nf range | (23 425 600, 3 808 124 100] | (10 497 600, 1 706 516 100]: still < 2³², but the low end is below 2²⁴ |
| rsqrt | documented valid for 2²⁴ < nf; t = ⌊2⁸²/nf⌋ fits 58 bits | must work down to nf = 10 497 601: t < 2⁵⁹ (**one more quotient bit**), r = ⌊2⁴¹/√nf⌋ up to 30 bits (L 26..30) |
| vnf patch table | 5 nf where OpenCV ≠ correctly rounded | `stretch_vnf_range.json`: the scan of [10 497 601, 3 808 124 100] finds **exactly the same 5** (3 of them ≤ 1 706 516 100). The new range [10 497 601, 23 425 600] adds none, so the table stays valid. |
| scale table / stripes | `win=24` | `win=20` (computed by the driver; the formula is already generic) |
| ROM | 2913 stumps, 25 stages, ≤ 211 weak/stage | alt 2135/22/213, eye 1066/24/93; same 3 weight tuples; leaves and stage thresholds are exact in 2⁻³⁸, so the existing fixed-point format works |
| alt2 trees | — | 1047 weak × 2 nodes (2094 features) and 3 leaves. Either evaluate both node features (2 feature evaluations per weak classifier, then select) or evaluate them in sequence. A per-weak shape bit (root-left-is-leaf vs root-right-is-leaf) is enough, since only the 2 shapes occur. |
| eye in faces | — | the eye cascade (stumps, 20×20) run on each face ROI as its own small frame; the minimum frame size check `sw < 24` becomes `< 20` |

---

### 繁體中文摘要

延伸項目 2 只擴充黃金模型，`rtl/` 完全沒有改動。新增的 `golden/haarexact/tree.py` 支援多節點決策樹弱分類器，`detect.py` 只加了一個不影響預設串接分類器的掛鉤。haarcascade_frontalface_alt.xml（20×20 stump）與 alt2.xml（2 節點樹）各在 320×240 與 640×480 各 100 張影像上，原始視窗與最終框都和 OpenCV 4.14 逐筆、依順序完全一致，0 不符。haarcascade_eye.xml 在 61 個人臉框裁切區域上也是 0 不符。樹的規則是用黑箱實驗求出的：從節點 0 開始，`value < threshold` 走 left，否則走 right；下一個索引 > 0 表示繼續到該節點，<= 0 表示停下並取 `leafValues[-next]`。1047 棵實際的 alt2 樹共 6.9 億個葉子決策，加上 160 棵隨機拓撲樹（含刻意製造的相等值），全部與 OpenCV 一致，而各種錯誤規則的負對照都會產生不符。20×20 串接分類器的變異數閘門（面積 324）恰好等於整數規則 nf > 10 497 600 = 324²·100，已對所有可能的 nf 做窮舉驗證。若要讓 RTL 支援這些串接分類器，需要：視窗參數改為 20×20、box filter 改為 18 列、NF_THR 改為 10 497 600，並讓 rsqrt 支援低於 2²⁴ 的 nf（除法商多 1 位元）；vnf 修補表不需要變動。alt2 還需要每個弱分類器 2 次特徵計算與一個形狀位元。
