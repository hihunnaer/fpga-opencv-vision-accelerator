# Stretch item 2: other OpenCV cascades on the golden model

OpenCV 4.14.0, single thread; 100 images per size (320x240, 640x480), strided over the 300-image G1 dataset. Lists compared in order (golden vs `detectMultiScale(img,1.1,0)` for raw windows, `detectMultiScale(img)` for final boxes).

| cascade | window | model | images | raw windows compared | raw mismatches | final boxes compared | final mismatches | runtime |
|---|---|---|---|---|---|---|---|---|
| haarcascade_frontalface_alt.xml | 20x20 | stumps (cascade.load + detect, unchanged) | 200 | 5531 | 0 | 242 | 0 | 436 s |
| haarcascade_frontalface_alt2.xml | 20x20 | 2-node trees (tree.load) | 200 | 6434 | 0 | 255 | 0 | 635 s |
| haarcascade_eye.xml (in 61 default-cascade face crops, 26-342 px) | 20x20 | stumps | 61 crops | 7342 | 0 | 101 | 0 | 126 s |

Per size:

| cascade | size | images | raw compared | raw mism | final compared | final mism |
|---|---|---|---|---|---|---|
| haarcascade_frontalface_alt.xml | 320x240 | 100 | 2412 | 0 | 119 | 0 |
| haarcascade_frontalface_alt.xml | 640x480 | 100 | 3119 | 0 | 123 | 0 |
| haarcascade_frontalface_alt2.xml | 320x240 | 100 | 2783 | 0 | 123 | 0 |
| haarcascade_frontalface_alt2.xml | 640x480 | 100 | 3651 | 0 | 132 | 0 |

Eye crops: 35 source images with faces (face boxes golden vs OpenCV mismatching images: 0); 44 crops with >= 1 final eye box.

## Variance gate for the 20x20 cascades (normrect (1,1,18,18), area 324)

- Float rule `nf > 0 && 324*(double)(float)(1/sqrt((double)nf)) < 0.1` is equivalent to the integer rule **nf > 10497600** (= 324^2 * 100 = 3240^2: True); checked exhaustively for every nf in [1, 1706516100]: 0 mismatches. (Same derivation for area 484 gives nf > 23425601; the default-cascade RTL uses 23425600 = 484^2*100, equivalent there only because 23425601 is unreachable.)
- nf = 10497600 reachable: True; nf = 10497601 reachable: False; reachable nf within +-12: [10497596, 10497600, 10497608, 10497611].
- OpenCV (accept-all 20x20 cascade) on 179 designed windows with exact nf (139 distinct values, all reachable nf within +-60 of the threshold plus a +-3000 sweep): 0 mismatches (87 pass). Mosaic 640x480: 394961 windows, 0 mismatches.
- Negative controls (mismatches, should be > 0): nf > 0: 92, std >= 10: 3, default-cascade threshold nf > 23425600: 87

## Tree rule (haarcascade_frontalface_alt2.xml), determined black-box

Per weak classifier start at node 0; value = (float)(weighted integer rect sum * vnf) (float32, as for stumps); next = (value < threshold) ? left : right (strict <); next > 0 continues at node `next` (index within the tree, any order); next <= 0 stops with leafValues[-next]. The leaf is added to the double stage sum (XML order); the stage rejects if sum < (float)(stageThreshold - 1e-5f). For alt2 both encodings occur: "0 1 f0 t0 -1 -2 f1 t1" (value<t0 -> leaf0, else node1: <t1 -> leaf1 else leaf2) and "1 0 f0 t0 -1 -2 f1 t1" (value<t0 -> node1: <t1 -> leaf1 else leaf2; else leaf0).

| experiment | trees | images | windows | leaf decisions | mismatches | rect-list mismatches |
|---|---|---|---|---|---|---|
| real_alt2_trees | 1047 | 6 | 29102700 | 692511975 | 0 | 0 |
| random_topologies | 160 | 1 per group | 1084467 | 17351472 | 0 | 0 |

Random topologies: nodes per tree histogram {4: 43, 3: 42, 2: 45, 1: 30}, 212 thresholds set to an exact float32 feature value of a real window (forced ties).

Negative controls (leaf decisions that differ from OpenCV; must be > 0):

| control | real alt2 trees | random topologies |
|---|---|---|
| '<=' instead of '<' | 11 | 32644 |
| left/right swapped | 692511975 | 17351472 |
| leaf array reversed (leaf = leaves[nodeCount + next]) | 475901817 | 14901883 |
| value in double (no float32 product rounding) | 4 | 60 |

## Cascade facts (for the RTL notes)

| file | win | stages | weak | nodes | max nodes/tree | features | weight tuples | leaves exact 2^-38 | stage thr exact 2^-38 | max weak/stage |
|---|---|---|---|---|---|---|---|---|---|---|
| haarcascade_frontalface_default.xml | 24x24 | 25 | 2913 | 2913 | 1 | 2913 | (-1,2) (-1,2,2) (-1,3) | True | True | 211 |
| haarcascade_frontalface_alt.xml | 20x20 | 22 | 2135 | 2135 | 1 | 2135 | (-1,2) (-1,2,2) (-1,3) | True | True | 213 |
| haarcascade_frontalface_alt2.xml | 20x20 | 20 | 1047 | 2094 | 2 | 2094 | (-1,2) (-1,2,2) (-1,3) | True | True | 109 |
| haarcascade_eye.xml | 20x20 | 24 | 1066 | 1066 | 1 | 1066 | (-1,2) (-1,2,2) (-1,3) | True | True | 93 |

Total runtime 1969 s.
