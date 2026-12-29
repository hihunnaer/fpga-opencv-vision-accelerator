"""Seeded frame-sequence library.

Every generator takes a random.Random (seeded by the test) and returns a FrameItem. Masks come from
golden/stimgen.py (shared with the other testbenches) or from the hand-made constructions below; they are then
encoded into gray pixels for a randomly chosen binarize mode (THRESH/POLARITY or MASK_MODE), so every shape is
exercised through every front-end path.
"""
from __future__ import annotations

import numpy as np

from ccl_common import MAX_LABELS, MAX_W, RESET_VAL
from golden import ccl_model as M
from golden import stimgen as G
from video_agent import FrameItem

# ------------------------------------------------------------------ hand-made constructions
# Merge-chain motifs found by a hill-climbing search over the golden model (find depth = 3, 4, 5). The last
# (empty) row is needed: the deep find happens while scanning the row *below* the last union.
_MOTIFS_TXT = {
    3: """
.......#
....#..#
..#.#..#
##.#.##.
........""",
    4: """
...........#
........#..#
....#..#...#
..#.#...#.#.
##.#.###.#..
............""",
    5: """
.............#
.........#...#
......#.#....#
....#.#..#...#
..#.#.#..#..#.
##.#.#.##.##..
..............""",
}
MOTIFS = {d: np.array([[1 if ch == "#" else 0 for ch in ln] for ln in t.strip().splitlines()], np.uint8)
          for d, t in _MOTIFS_TXT.items()}


def chain_frame(h, w, rng, depths=(3, 4, 5), n=None, noise=0.0):
    """Embed chain motifs (each with a 1-pixel background margin) at random free positions; optional sparse
    noise pixels elsewhere (kept off the motif margins so the motif's union order is unchanged)."""
    m = np.zeros((h, w), np.uint8)
    used = np.zeros((h, w), bool)
    n = n if n is not None else rng.randint(1, 4)
    for _ in range(n):
        mot = MOTIFS[rng.choice(depths)]
        mh, mw = mot.shape
        if mh + 2 > h or mw + 2 > w:
            continue
        for _try in range(20):
            y, x = rng.randrange(0, h - mh + 1), rng.randrange(0, w - mw + 1)
            y0, x0, y1, x1 = max(0, y - 1), max(0, x - 1), min(h, y + mh + 1), min(w, x + mw + 1)
            if not used[y0:y1, x0:x1].any():
                m[y:y + mh, x:x + mw] = mot
                used[y0:y1, x0:x1] = True
                break
    if noise > 0:
        r = np.random.default_rng(rng.randrange(1 << 30))
        nz = (r.random((h, w)) < noise) & ~used
        m[nz] = 1
    return m


def lattice_labels(h, w, nlabels):
    """Spacing-2 dot lattice with exactly nlabels isolated dots (labels_used = nlabels, < 256 no overflow)."""
    m = np.zeros((h, w), np.uint8)
    cnt = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if cnt < nlabels:
                m[y, x] = 1
                cnt += 1
    return m


def comb_merges(h, w, teeth):
    """`teeth` vertical teeth joined by a bottom spine: one row with teeth-1 unions."""
    m = np.zeros((h, w), np.uint8)
    xs = list(range(0, w, 2))[:teeth]
    for x in xs:
        m[:h - 1, x] = 1
    if xs:
        m[h - 1, xs[0]:xs[-1] + 1] = 1
    return m


# ------------------------------------------------------------------ encoding / config
def default_cfg(w, h):
    c = dict(RESET_VAL)
    c["WIDTH"], c["HEIGHT"] = w, h
    return c


def encode(mask, rng, mode=None):
    """Gray image + config that binarizes to `mask` exactly. mode: pol0 | pol1 | mask | None (random)."""
    h, w = mask.shape
    mode = mode or rng.choice(["pol0", "pol0", "pol1", "mask"])
    cfg = default_cfg(w, h)
    r = np.random.default_rng(rng.randrange(1 << 30))
    m = mask.astype(np.int64) != 0
    if mode == "mask":
        cfg["MASK_MODE"] = 1
        cfg["THRESH"] = rng.randrange(256)          # ignored by the DUT in MASK_MODE
        cfg["POLARITY"] = rng.randrange(2)          # ignored
        img = (r.integers(0, 128, (h, w)) * 2 + m).astype(np.uint8)
    else:
        t = rng.choice([0, 127, 254, rng.randrange(255)])
        cfg["THRESH"] = t
        hi = r.integers(t + 1, 256, (h, w))         # > THRESH
        lo = r.integers(0, t + 1, (h, w))           # <= THRESH
        if mode == "pol1":
            cfg["POLARITY"] = 1
            img = np.where(m, lo, hi)
        else:
            img = np.where(m, hi, lo)
        img = img.astype(np.uint8)
    chk = M.binarize(img, cfg["THRESH"], cfg["POLARITY"], cfg["MASK_MODE"])
    assert (chk == m).all()
    return img, cfg


def item_from_mask(mask, rng, tag, mode=None, morph=None, min_area=None, bp=None, gap=None, malformed=None,
                   chaos=False):
    img, cfg = encode(mask, rng, mode)
    cfg["MORPH_EN"] = int(morph if morph is not None else rng.random() < 0.15)
    cfg["MIN_AREA"] = int(min_area if min_area is not None else
                          (0 if rng.random() < 0.75 else rng.choice([1, 2, 3, 5, 8, 20, 100])))
    it = FrameItem(tag, img=img, cfg=cfg, gap=gap if gap is not None else rng.choice([0.0, 0.0, 0.1, 0.4]),
                   bp=bp or rng.choice(["none", "low", "high"]), chaos=chaos, tag=tag)
    if malformed:
        make_malformed(it, malformed, rng)
    return it


def make_malformed(it, kind, rng):
    h, w = it.img.shape
    n = h * w
    it.malformed = kind
    it.mal_trail = rng.randrange(0, 6)
    if kind == "early_eol":
        assert w >= 2
        cands = [p for p in range(n) if p % w != w - 1]
        it.mal_pos = rng.choice(cands)
    elif kind == "late_eol":
        rows = list(range(h))
        it.mal_pos = rng.choice(rows) * w + (w - 1)
    elif kind == "mid_sof":
        assert n >= 2
        it.mal_pos = rng.randrange(1, n)
    elif kind == "stray":
        it.mal_trail = rng.randrange(1, 5)
    return it


# ------------------------------------------------------------------ frame-size policy
def pick_size(rng, policy="mixed"):
    if policy == "uniform":
        return rng.randint(1, MAX_W), rng.randint(1, MAX_W)
    k = rng.random()
    if k < 0.12:     # min: 1xN or Nx1
        return (1, rng.randint(1, MAX_W)) if rng.random() < 0.5 else (rng.randint(1, MAX_W), 1)
    if k < 0.40:     # max: 64 wide or tall
        a = rng.choice([MAX_W, rng.randint(1, MAX_W)])
        return (MAX_W, a) if rng.random() < 0.5 else (a, MAX_W)
    if k < 0.65:     # odd
        return rng.randrange(3, MAX_W, 2), rng.randrange(3, MAX_W, 2)
    return rng.randint(2, MAX_W), rng.randint(2, MAX_W)


# ------------------------------------------------------------------ strategies
def random_item(rng, i):
    """Pure random: uniform size, uniform density, uniformly random config and knobs."""
    w, h = pick_size(rng, "uniform")
    p = rng.random()
    mask = (np.random.default_rng(rng.randrange(1 << 30)).random((h, w)) < p).astype(np.uint8)
    return item_from_mask(mask, rng, f"random_p{p:.2f}", morph=rng.random() < 0.5,
                          min_area=rng.choice([0, rng.randrange(0, 30)]))


LIB_SHAPES = ["random", "salt", "spiral", "comb_up", "comb_down", "rings", "staircase", "u", "w", "lattice2",
              "lattice3", "lattice5", "single", "full", "empty", "border", "checker", "rects", "pcb"]


def constrained_item(rng, i):
    """Constrained-random sequence library: weighted shape choice, corner-biased sizes, config modes,
    occasional malformed frames and config chaos."""
    k = rng.random()
    w, h = pick_size(rng)
    if k < 0.10:     # gray image path (THRESH/POLARITY + MORPH)
        img = G.blobs_gray(h, w, rng.randrange(1 << 30), n=rng.randint(1, 30))
        cfg = default_cfg(w, h)
        cfg["THRESH"] = rng.randrange(40, 200)
        cfg["POLARITY"] = rng.randrange(2)
        cfg["MORPH_EN"] = rng.randrange(2)
        cfg["MIN_AREA"] = rng.choice([0, 0, 2, 10])
        return FrameItem("gray", img=img, cfg=cfg, gap=rng.choice([0.0, 0.2]), bp=rng.choice(["none", "low", "high"]),
                         tag="gray")
    if k < 0.22:     # merge-chain motifs (depth >= 3)
        w, h = max(w, 16), max(h, 9)
        mask = chain_frame(h, w, rng, noise=rng.choice([0.0, 0.0, 0.02]))
        return item_from_mask(mask, rng, "chain", morph=False, min_area=0)
    if k < 0.30:     # label occupancy sweep: lattice with a chosen number of labels / overflow
        w, h = MAX_W, MAX_W
        nl = rng.choice([rng.randrange(1, MAX_LABELS), rng.randrange(MAX_LABELS - 30, MAX_LABELS + 40)])
        mask = lattice_labels(h, w, nl)
        return item_from_mask(mask, rng, f"lattice_n{nl}", morph=False, min_area=0)
    if k < 0.36 and w * h >= 4 and w >= 2:   # malformed
        kind = rng.choice(["early_eol", "late_eol", "mid_sof", "stray"])
        mask = G.shape(rng.choice(LIB_SHAPES), h, w, rng.randrange(1 << 20))
        return item_from_mask(mask, rng, f"mal_{kind}", morph=rng.random() < 0.2, malformed=kind)
    name = rng.choice(LIB_SHAPES)
    mask = G.shape(name, h, w, rng.randrange(1 << 20))
    return item_from_mask(mask, rng, name, chaos=rng.random() < 0.05)
