# PCB model selection on the validation set (v2.1 clean protocol; v2.2 offset-head retraining; v2.5a mousebite fix)

## v2.5a: fixing the mousebite / centre-F1 regression of the offset head

Rules written before any v2.5 training (`build/pcb/v25/preregistration.md`), verbatim, including amendment A1
(added after the first two runs, before the other two had produced a checkpoint):

```
# v2.5a PCB protocol: decisions fixed BEFORE any v2.5 PCB training (written 2026-12-22 08:50 UTC, before results)

Problem: the v2.2 14-channel (offset-head) PCB model has val centre F1 0.8303 vs 0.8454 for the v2.1 12-channel
model (test 0.832 vs 0.843, > 0.01 gate); mousebite val F1 0.515 -> 0.397. Data unchanged (pcb_train / pcb_val /
pcb_test / pcb_hw of v2.1; pcb_test SHA-1 473d72922415e56f129b5da1b87912b3ecde6eb6, pcb_val
3ca782f0676de76ffd33183807d37a089085aba4).

Diagnosis already done on val only (build/pcb/v25/diag.md, python/streamdet/diag_pcb.py), from the existing
checkpoints, before writing this:
  * not the offset decoding: ignoring dx/dy (centre = cell centre) gives the same val F1 (0.8300 vs 0.8303) and
    the same mousebite F1 (0.395 vs 0.397);
  * not mainly the single global THRESH: per-class thresholds tuned on val (oracle, optimistic) reach only
    0.8339 for v2.2 ep43 (v2.1 ep45: 0.8492);
  * the offset loss is already applied only at GT-centre cells (train.loss_fn gathers at `ind`), so "offset loss
    at cells without an object" is ruled out by construction;
  * the logits at GT-centre cells are lower for every class in v2.2 (mean int logit/256: open 1.38 -> 0.77,
    copper 2.40 -> 1.72, missing_hole 1.79 -> 1.14, mousebite -0.73 -> -0.97), mousebite TP 285 -> 210 with
    more misses without any detection (438 -> 490) and more class confusion (15 -> 38); the training focal loss
    ends at 0.396 vs 0.347 (v2.1) while the offset L1 term is 0.196 (size L1 0.079). Working hypothesis: the
    offset regression competes with the heatmap for the shared 32-channel trunk; mousebite, the class closest
    to the threshold, loses most. Run-to-run variance is not yet measured (one run per head).

Candidates (all: v2.2 recipe = 45 epochs (4 float, 37 QAT, 4 exact), bs 32, lr 2e-3, --aug-per-channel, --arch pcb
(14-channel head, same trunk widths => only the weight ROMs of rtl/generated/F4_pcb change), --quick-val 100,
--save-exact-ckpts; 1 torch thread per run, at most 2 runs in parallel; seed 0 unless stated):
  C0  v2.2 run as committed (seed 0, offset-loss weight 1.0)            -- existing, val 0.8303 (ep43)
  C1  same recipe, --seed 1                                              -- run-to-run variance + candidate
  C2  --off-detach: offset loss trains only the offset rows of the 1x1 head, no gradient into the trunk
      (forward / export / integer model unchanged)
  C3  --off-w 0.25 (offset-loss weight 1.0 -> 0.25)
  C4  --cls-w 2:2.0 (mousebite focal-loss weight x2, offset weight 1.0)
  V   variance reference only, NOT a candidate: v2.1 12-channel recipe with --seed 1 (run last, only if time
      allows; it does not change any decision below).
Run order: (C2, C1) in parallel, then (C3, C4). No other candidate is added after seeing results, except that
the decisions below are applied as written. No checkpoint averaging.

How val decides:
  1. Per run: the 4 exact-epoch checkpoints (ep 42..45), highest pcb_val centre F1 at its own val THRESH
     (select_pcb rule; ties -> earlier epoch).
  2. Across runs C0..C4: the highest pcb_val centre F1 (select_pcb, same evaluation) is the v2.5 candidate.
     Mousebite val F1 is reported for every run but is not a separate criterion.
  3. THRESH of the chosen model: middle of the val F1 plateau on the integer model (export.py).
  Note: picking the best of 5 runs x 4 checkpoints on val is optimistic on val; the one test look below is the
  unbiased number and is reported whatever it is.

Success criterion (val only): the chosen 14-channel model's pcb_val centre F1 >= 0.8354 (= v2.1 val 0.8454 - 0.01).
  * success: it becomes the PCB model (model/pcb_qat.pt, model/pcb_int.*), F4_pcb ROMs regenerated (14-channel
    head, packet v2 unchanged). The test-only baseline is retrained with the same recipe change (channel 1,
    seed 0, same checkpoint rule) so that the baseline comparison stays like with like.
  * fallback (no candidate reaches 0.8354): the offset head becomes optional for PCB. The PCB default ships the
    v2.1 12-channel model (committed in fc1bc8e, val 0.8454) in the packet-v2 F4_pcb top with a 12-channel head
    (dx = dy = 4 = cell centre; already supported by gen_rtl, contract §4.4), and the best 14-channel candidate
    stays selectable (separate model files and make variable). The test-only baseline is then the v2.1
    12-channel baseline.

Amendment A1 (written 2026-12-22 10:37 UTC, AFTER the C1 and C2 val results, BEFORE any C3/C4 checkpoint exists;
deviation from the rules above, reported as such):
  Round-1 val results (select_pcb): C1 best ep45 F1 0.8425; C2 best ep45 F1 0.8450. C2 (stop-gradient) restores the
  heatmap but its offset channels are nearly useless (mousebite mean centre error 2.84 px, v2.1 cell centre 2.95;
  val COCO mAP@[.5:.95] all maxima 0.085 vs 0.395 for C1 and 0.350 for v2.2, val_iou_pcb). The rules above did not
  foresee a candidate that keeps the 14 channels but loses what they are for. Added qualification, val only:
  a candidate qualifies only if its val COCO mAP@[.5:.95] over all local maxima (val_iou_pcb) is >= 0.350 (the v2.2
  model's). Among qualifying candidates rule 2 applies unchanged (highest val centre F1). Under the unamended rule C2
  would be chosen; that is reported next to the decision. Nothing else changes.

Test: exactly one `eval_pcb --final --rerun-reason "v2.5 mousebite fix"` with the final chosen model(s); the
entry count in build/pcb/test_eval_once.json is reported (expected #3). Whatever comes out is reported; if test
centre F1 is still more than 0.01 below 0.843 that is reported, nothing is re-tuned on test.
```

### Diagnosis on val (existing checkpoints; `python -m streamdet.diag_pcb`, build/pcb/v25/diag.md)

| model | head | THRESH | P / R / F1 | mousebite P / R / F1 | mousebite TP / FP / missed (no det) / missed (other class) | F1 with dx/dy ignored (MB) | per-class-THRESH oracle F1 | MB mean logit at GT cell |
|---|---|---|---|---|---|---|---|---|
| v2.1 ep45 | 12 | −62 | 0.913 / 0.787 / 0.8453 | 0.774 / 0.386 / 0.515 | 285 / 83 / 438 / 15 | — | 0.8492 | −0.73 |
| v2.2 ep43 | 14 | −116 | 0.891 / 0.777 / 0.8303 | 0.658 / 0.285 / 0.397 | 210 / 109 / 490 / 38 | 0.8300 (0.395) | 0.8339 | −0.97 |

(THRESH found on a step-2 grid here, so −62 instead of select_pcb's −63.) Conclusions are in the preregistration
above: neither the offset decoding nor the single THRESH explains the drop, and the offset loss already acts only
at GT cells. The heatmap itself is weaker: logits at the GT cells are lower for every class, and the training
focal loss ends higher.

### Runs (`pcb_val`, select_pcb: best exact-epoch checkpoint of each run; IoU metrics from `val_iou_pcb`)

Training: 1 thread per run on a shared machine, 2,739–5,160 s per run.

| run | change vs v2.2 recipe | best ckpt | THRESH | centre P / R / F1 | mousebite F1 | val COCO mAP (all maxima) | VOC mAP@0.5 (all) | qualifies (A1) |
|---|---|---|---|---|---|---|---|---|
| C0 (v2.2, committed) | — (seed 0) | ep43 | −116 | 0.891 / 0.777 / 0.8303 | 0.397 | 0.350 | 0.781 | yes |
| **C1** | `--seed 1` | **ep45** | −102 | 0.898 / 0.793 / **0.8425** | 0.475 | **0.395** | 0.811 | yes |
| C2 | `--off-detach` (stop-gradient) | ep45 | −46 | 0.918 / 0.783 / 0.8450 | 0.467 | 0.085 | 0.352 | **no** |
| C3 | `--off-w 0.25` | ep45 | −67 | 0.905 / 0.791 / 0.8442 | 0.464 | 0.294 | 0.766 | **no** |
| C4 | `--cls-w 2:2.0` (mousebite x2) | ep44 | −52 | 0.898 / 0.793 / 0.8422 | 0.621 | 0.337 | 0.771 | **no** |
| *V (variance only, not a candidate)* | *v2.1 12-ch recipe, `--seed 1`* | *ep45* | *−66* | *0.920 / 0.822 / 0.8682* | *0.596* | — | — | — |
| *v2.1 (12-ch, seed 0), reference* | — | ep45 | −63 | 0.912 / 0.788 / 0.8454 | 0.515 | 0.055 | 0.259 | — |

Every checkpoint (val, centre F1 at its own THRESH):

| run | ep42 | ep43 | ep44 | ep45 |
|---|---|---|---|---|
| C1 | 0.8378 | 0.8373 | 0.8335 | **0.8425** |
| C2 | 0.8361 | 0.8365 | 0.8342 | 0.8450 |
| C3 | 0.8304 | 0.8416 | 0.8271 | 0.8442 |
| C4 | 0.8396 | 0.8330 | 0.8422 | 0.8408 |
| V | 0.8606 | 0.8574 | 0.8638 | 0.8682 |

Per-class val F1 of every checkpoint: build/pcb/v25/sel_r1.md, sel_r2.md, sel_v.md (same table layout as below).

**Decision.** With amendment A1, the qualifying runs are C0 and C1, and C1 ep45 has the higher val centre F1:
**0.8425 ≥ 0.8354, success**. It becomes the PCB model (integer export: THRESH **−102**, val F1 0.8426).
**Without A1, C2 ep45 (0.8450) would have been chosen**, but its offsets are almost useless: val COCO mAP 0.085,
mousebite centre error 2.84 px against 2.95 px for plain cell centres. C3 and C4 also miss the A1 bar. They
recover centre F1 but give up offset quality (C3) or short/spur F1 (C4: mousebite 0.621, short 0.731, spur 0.768).
The C1 recipe is the v2.2 recipe, so the test-only baseline stays the v2.2 baseline (seed 0, ep43, THRESH −122).
Retraining it with the same recipe and seed 0 would be the same run.

**What the variance runs say (read this before calling it a fix).** Two seeds per head, same recipe, val centre F1:

| head | seed 0 | seed 1 |
|---|---|---|
| 12 ch (v2.1 recipe) | 0.8454 (MB 0.515) | 0.8682 (MB 0.596) |
| 14 ch (v2.2 recipe) | 0.8303 (MB 0.397) | 0.8425 (MB 0.475) |

Seed-to-seed spread is 0.012–0.023 for both heads. That is as large as the regression itself, so v2.2's single
run could not separate the two. At equal seed, the 14-channel head is still 0.015 / 0.026 below the 12-channel
head, and mousebite is ~0.12 lower. (The seeds are not strictly paired: the head size changes the random stream
after the head is built.) The offset head has a real cost on PCB that none of the RTL-neutral fixes removed
without giving up what the offset is for. The chosen model meets the gate because seed 1 is a good draw overall.
The 0.01 gate is measured against the v2.1 seed-0 model, not against a seed-matched 12-channel model. A 12-channel
seed-1 model (V) would have val 0.868 but no offsets. It was trained only as a variance reference and is not
shipped.

**Test** (entry #3 of `build/pcb/test_eval_once.json`, `--rerun-reason "v2.5 mousebite fix"`, once): centre F1
**0.837** (P 0.888 / R 0.791), mousebite 0.459, VOC mAP@0.5 0.761 @THRESH / 0.800 all, COCO mAP 0.379 / 0.393,
AP75 0.324. Details: [pcb.md](pcb.md) §v2.5a and [pcb_quality.md](pcb_quality.md).

## v2.2: 14-channel head (sub-cell centre offset), same protocol

Rules written before any v2.2 PCB training (`build/pcb/v22/preregistration.md`, 2026-12-08 06:43 UTC), verbatim:

```
1. Generator variant: unchanged ('small', the v2.1 decision). No new variant experiment.
2. Schedule: 45 epochs (4 float, 37 QAT, 4 exact), bs 32, lr 2e-3, --aug-per-channel, 2 threads, seed 0,
   offset-loss weight 1.0 (train.py default, same as the MNIST v2.2a model). The 30-epoch candidate is
   not re-run (v2.1 chose 45 on val for both models; no new schedule search).
   Checkpoint: the 4 exact-epoch checkpoints (ep 42..45); choose the highest pcb_val centre F1 at its own
   val THRESH (select_pcb; ties -> earlier epoch). Same rule for the test-only baseline (channel 1),
   which is also retrained with the 14-channel head so that the IoU metrics compare like with like.
3. THRESH: middle of the val F1 plateau on the integer model (export.py). |ref - test| levels: chosen on
   val inside eval_pcb (unchanged).
4. Test: `eval_pcb --final --rerun-reason "v2.2 offset head, new model (14-ch head); ..."` once with the
   chosen models; whatever comes out is reported. The test set was already evaluated once in v2.1
   (v2.1 test results are known to the author); the decision to add the offset head was made for all
   models (MNIST, shapes, PCB) as a packet-format change, not from PCB test numbers, and none of the
   v2.2 PCB choices above depends on test data.
5. If the 14-channel model's val centre F1 is lower than the v2.1 model's val F1 (0.8454), it is still
   the v2.2 model (the hardware emits v2); the drop is reported, not tuned away on test.
```

### 2-channel model, 14-channel head (`pcb_val`)

Validation set `pcb_val` (1000 pairs, 3936 defects), channels all; training 2,761 s (2 threads, shared machine).

| candidate | THRESH | P / R / F1 (centre) | centre mAP | open | short | mousebite | spur | copper | pinhole | missing_hole |
|---|---|---|---|---|---|---|---|---|---|---|
| v22_pcb_e45_ep42 | -66 | 0.891 / 0.765 / 0.8230 | 0.8157 | 0.913 | 0.771 | 0.373 | 0.800 | 0.978 | 0.843 | 0.970 |
| **v22_pcb_e45_ep43** | -116 | 0.891 / 0.777 / 0.8303 | 0.8162 | 0.898 | 0.777 | 0.397 | 0.824 | 0.989 | 0.860 | 0.969 |
| v22_pcb_e45_ep44 | -71 | 0.892 / 0.773 / 0.8284 | 0.8172 | 0.896 | 0.789 | 0.390 | 0.823 | 0.985 | 0.851 | 0.971 |
| v22_pcb_e45_ep45 | -89 | 0.888 / 0.773 / 0.8265 | 0.8238 | 0.897 | 0.785 | 0.356 | 0.810 | 0.984 | 0.844 | 0.969 |
| *v2.1 12-ch model (ep45), for reference* | -63 | 0.912 / 0.788 / 0.8454 | 0.8346 | 0.928 | 0.762 | 0.515 | 0.807 | 0.992 | 0.840 | 0.969 |

Chosen: epoch 43 (rule 2); integer export THRESH **−116** (val F1 0.8303, P 0.891, R 0.777). Rule 5 applies:
val F1 is 0.015 below the v2.1 12-channel model, almost entirely in mousebite (0.515 → 0.397; short and spur
improve slightly). Reported as is.

### Test-only baseline, 14-channel head (`pcb_val`, channel 1)

Training 4,263 s (2 threads, shared machine).

| candidate | THRESH | P / R / F1 (centre) | centre mAP | open | short | mousebite | spur | copper | pinhole | missing_hole |
|---|---|---|---|---|---|---|---|---|---|---|
| v22_testonly_e45_ep42 | -62 | 0.788 / 0.694 / 0.7379 | 0.7457 | 0.752 | 0.641 | 0.331 | 0.732 | 0.880 | 0.750 | 0.919 |
| **v22_testonly_e45_ep43** | -125 | 0.788 / 0.708 / 0.7456 | 0.7432 | 0.745 | 0.677 | 0.415 | 0.749 | 0.919 | 0.725 | 0.922 |
| v22_testonly_e45_ep44 | -98 | 0.799 / 0.699 / 0.7455 | 0.7445 | 0.741 | 0.646 | 0.375 | 0.736 | 0.910 | 0.748 | 0.934 |
| v22_testonly_e45_ep45 | -79 | 0.750 / 0.706 / 0.7277 | 0.7527 | 0.670 | 0.651 | 0.341 | 0.744 | 0.916 | 0.747 | 0.930 |
| *v2.1 12-ch baseline (ep43), for reference* | -61 | 0.822 / 0.727 / 0.7717 | 0.7906 | 0.768 | 0.732 | 0.487 | 0.743 | 0.919 | 0.768 | 0.925 |

Chosen: epoch 43 (ep 44 is 0.0001 lower); integer export THRESH **−122** (val F1 0.7461). Test evaluation:
`eval_pcb --final --rerun-reason "v2.2 offset head, new model (14-ch head, PCB ep43 and test-only ep43, selected
on pcb_val per build/pcb/v22/preregistration.md); single evaluation of the v2.2 models"`, entry #2 of
`build/pcb/test_eval_once.json`; results in [pcb.md](pcb.md) §v2.2.

## v2.1 (12-channel head)

Every number on this page is on a **validation** set (never on `pcb_test`); produced by `python3 -m streamdet.select_pcb` (PyTorch exact fake-quant heads, all local maxima, THRESH = middle of the centre-F1 plateau, centre P/R/F1 per class at that THRESH; centre mAP over all maxima). Narrative and test results: [pcb.md](pcb.md) §v2.1. Raw logs: `build/pcb/v21/` (untracked).

## Pre-registered rules (written before any v2.1 training)

Data: per-pair seeds, train 1,000,000+i (8000, 128x128), val 2,000,000+i (1000, 256x256),
test 3,000,000+i (1000, 256x256), hw 4,000,000+i (48, 256x256). Test generated only once the
generator variant is fixed; never read before the final `eval_pcb --final`.

1. Generator variant (mousebite 'large' 0.9-1.6 px / traces >= 2.6 px vs 'small' 0.7-1.4 px / >= 2.4 px):
   train the 2-channel net with the v2.0 schedule (30 ep) on each variant's train set, evaluate the
   final checkpoint on each variant's own val set (1000 pairs) and cross (model of one variant on the
   other variant's val). Keep 'large' iff
     (a) the 'small' model's mousebite centre F1 on small-val is < 0.30 (class not learnable at that bite
         size from these images), and
     (b) the 'large' model's mean centre F1 over the 6 other classes on large-val is >= the 'small'
         model's on small-val - 0.02 (the change does not buy its gain by hurting the rest).
   Otherwise revert to 'small' (original definition).
2. Schedule / checkpoint: candidates 30 and 45 epochs (4 float, 4 exact), each of the 4 exact-epoch
   checkpoints; choose the highest val centre F1 at its val THRESH (ties -> earlier candidate). Same rule,
   same candidates for the test-only baseline.
3. THRESH: middle of the val F1 plateau (export.py, integer model). |ref - test| levels: chosen on val
   (eval_pcb, unchanged).
4. Test: `eval_pcb --final` once with the chosen models; whatever comes out is reported.

## Step 1: generator variant, models on the 'large'-bite val set (`pcb_mbL_val`)

Validation set `pcb_mbL_val` (1000 pairs, 3936 defects), channels all

| candidate | THRESH | P / R / F1 (centre) | centre mAP | open | short | mousebite | spur | copper | pinhole | missing_hole |
|---|---|---|---|---|---|---|---|---|---|---|
| mbL_model | -76 | 0.865 / 0.776 / 0.8180 | 0.7979 | 0.895 | 0.718 | 0.471 | 0.756 | 0.987 | 0.818 | 0.968 |
| **mbS_model** | -84 | 0.900 / 0.767 / 0.8280 | 0.8070 | 0.910 | 0.710 | 0.440 | 0.775 | 0.994 | 0.821 | 0.963 |

## Step 1: generator variant, models on the 'small'-bite val set (`pcb_mbS_val`)

Validation set `pcb_mbS_val` (1000 pairs, 3936 defects), channels all

| candidate | THRESH | P / R / F1 (centre) | centre mAP | open | short | mousebite | spur | copper | pinhole | missing_hole |
|---|---|---|---|---|---|---|---|---|---|---|
| mbL_model | -53 | 0.888 / 0.744 / 0.8098 | 0.7868 | 0.903 | 0.715 | 0.397 | 0.743 | 0.986 | 0.817 | 0.968 |
| **mbS_model** | -86 | 0.901 / 0.753 / 0.8205 | 0.7954 | 0.919 | 0.712 | 0.378 | 0.779 | 0.993 | 0.824 | 0.962 |

## Step 2: schedule / checkpoint, 2-channel model (`pcb_val`)

Validation set `pcb_val` (1000 pairs, 3936 defects), channels all

| candidate | THRESH | P / R / F1 (centre) | centre mAP | open | short | mousebite | spur | copper | pinhole | missing_hole |
|---|---|---|---|---|---|---|---|---|---|---|
| mbS_e30_ep27 | -117 | 0.887 / 0.757 / 0.8166 | 0.7847 | 0.920 | 0.665 | 0.352 | 0.771 | 0.993 | 0.827 | 0.968 |
| mbS_e30_ep28 | -99 | 0.890 / 0.741 / 0.8084 | 0.7733 | 0.919 | 0.633 | 0.369 | 0.753 | 0.983 | 0.815 | 0.962 |
| mbS_e30_ep29 | -68 | 0.881 / 0.742 / 0.8056 | 0.7773 | 0.879 | 0.656 | 0.309 | 0.768 | 0.992 | 0.839 | 0.973 |
| mbS_e30_ep30 | -86 | 0.901 / 0.753 / 0.8205 | 0.7954 | 0.919 | 0.712 | 0.378 | 0.779 | 0.993 | 0.824 | 0.962 |
| pcb_e45_ep42 | -52 | 0.926 / 0.773 / 0.8427 | 0.8302 | 0.929 | 0.776 | 0.492 | 0.803 | 0.993 | 0.820 | 0.970 |
| pcb_e45_ep43 | -63 | 0.903 / 0.782 / 0.8382 | 0.8265 | 0.923 | 0.761 | 0.520 | 0.795 | 0.986 | 0.840 | 0.976 |
| pcb_e45_ep44 | -66 | 0.903 / 0.789 / 0.8421 | 0.8335 | 0.924 | 0.755 | 0.514 | 0.784 | 0.993 | 0.853 | 0.972 |
| **pcb_e45_ep45** | -63 | 0.912 / 0.788 / 0.8454 | 0.8346 | 0.928 | 0.762 | 0.515 | 0.807 | 0.992 | 0.840 | 0.969 |

## Step 2: schedule / checkpoint, test-only baseline (`pcb_val`, channel 1)

Validation set `pcb_val` (1000 pairs, 3936 defects), channels 1

| candidate | THRESH | P / R / F1 (centre) | centre mAP | open | short | mousebite | spur | copper | pinhole | missing_hole |
|---|---|---|---|---|---|---|---|---|---|---|
| testonly_e30_ep27 | -103 | 0.771 / 0.684 / 0.7253 | 0.7325 | 0.712 | 0.693 | 0.381 | 0.643 | 0.890 | 0.743 | 0.908 |
| testonly_e30_ep28 | -82 | 0.797 / 0.669 / 0.7272 | 0.7287 | 0.712 | 0.701 | 0.388 | 0.662 | 0.911 | 0.712 | 0.912 |
| testonly_e30_ep29 | -88 | 0.780 / 0.678 / 0.7255 | 0.7193 | 0.708 | 0.656 | 0.400 | 0.647 | 0.901 | 0.744 | 0.918 |
| testonly_e30_ep30 | -64 | 0.800 / 0.655 / 0.7205 | 0.7237 | 0.711 | 0.638 | 0.374 | 0.659 | 0.917 | 0.682 | 0.918 |
| testonly_e45_ep42 | -77 | 0.806 / 0.718 / 0.7597 | 0.7779 | 0.746 | 0.748 | 0.452 | 0.740 | 0.910 | 0.748 | 0.925 |
| **testonly_e45_ep43** | -61 | 0.822 / 0.727 / 0.7717 | 0.7906 | 0.768 | 0.732 | 0.487 | 0.743 | 0.919 | 0.768 | 0.925 |
| testonly_e45_ep44 | -81 | 0.805 / 0.720 / 0.7601 | 0.7746 | 0.755 | 0.748 | 0.488 | 0.738 | 0.903 | 0.720 | 0.931 |
| testonly_e45_ep45 | -68 | 0.809 / 0.720 / 0.7615 | 0.7723 | 0.744 | 0.736 | 0.462 | 0.748 | 0.915 | 0.757 | 0.914 |

`mbL_model` / `mbS_model` = 2-channel net, 30 epochs (v2.0 schedule), final checkpoint, trained on the 'large' / 'small' variant's training set (same seeds, so the layouts are identical; only the mousebite geometry differs). `mbS_e30` = `mbS_model`'s exact-epoch checkpoints: the canonical `pcb_train` / `pcb_val` are byte-identical to `pcb_mbS_train` / `pcb_mbS_val` (SHA-1 in `build/data/pcb_manifest.json`). Bold = highest val F1.
