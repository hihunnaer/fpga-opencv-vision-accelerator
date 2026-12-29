"""Synthetic range images for the CCL stress tests of the v2.0 core (docs/verification_plan.md R40-R44).

All patterns are built in STREAM coordinates (array [col, ring], row = azimuth column) and injected directly as
range images (no simulator). Obstacle pixels get range R_OBST = 2 m: with H_SENSOR = 1.73 m every ring then has
z in [0.88, 2.25] m > Z_TOL, so no column is ever seeded as ground and every return is an obstacle; background is
range 0 (no return). Neighbours at equal range always pass the angle test (beta ~ 90 deg), so a binary mask at
constant range is exactly binary 4-connected CCL. Range-modulated patterns break chosen links:
left (ring) link needs min/max > B_LEFT/A_LEFT = 0.887, up (azimuth) link needs min/max > B_UP/A_UP = 0.967.
"""
import numpy as np

R_OBST = 1000          # 2 m in 2 mm units


def img(mask, r=R_OBST):
    m = np.asarray(mask, bool)
    return np.where(m, r, 0).astype(np.uint32)


def _spiral(h, w):
    """1-pixel-wide square spiral path with 1-pixel gaps between laps (one 4-connected object)."""
    sq = np.zeros((h, w), bool)
    y = x = 0
    sq[0, 0] = True
    dirs = [(0, 1), (1, 0), (0, -1), (-1, 0)]
    k = 0
    while True:
        j = k // 2
        n = (w - 1 if j == 0 else w - 1 - 2 * (j - 1)) if k % 2 == 0 else h - 1 - 2 * j
        if n <= 0:
            break
        dy, dx = dirs[k % 4]
        for _ in range(n):
            y, x = y + dy, x + dx
            sq[y, x] = True
        k += 1
    return sq


def spiral(cols=1024, rings=32, size=32, gap=4):
    """Square spirals (size columns x rings) stacked along the azimuth: one long thin object each, the path
    turns every lap so labels merge repeatedly."""
    m = np.zeros((cols, rings), bool)
    for c0 in range(0, cols - size, size + gap):
        m[c0:c0 + size, :] = _spiral(size, rings)
    return m


def nested_u(cols=1024, rings=32, depth=7, period=64, invert=False):
    """Concentric U shapes (opening towards column 0 in stream order unless invert): every arm starts its own
    label and the arms merge at the bottom, innermost first: a chain of merges per U."""
    m = np.zeros((cols, rings), bool)
    for c0 in range(0, cols - period, period):
        for k in range(depth):
            lft, rgt = 2 * k, rings - 1 - 2 * k
            top, bot = c0 + 2 * k, c0 + period - 4 - 2 * k
            if lft >= rgt or top >= bot:
                break
            m[top:bot + 1, lft] = True
            m[top:bot + 1, rgt] = True
            m[bot, lft:rgt + 1] = True
    return m[::-1] if invert else m


def w_shape(cols=1024, rings=32, period=48):
    """W shapes: 4 arms that merge pairwise at two bottoms and through the middle top."""
    m = np.zeros((cols, rings), bool)
    for c0 in range(0, cols - period, period):
        h = period - 6
        for a in (0, 10, 20, 30):
            if a < rings:
                m[c0:c0 + h, a] = True
        m[c0 + h - 1, 0:11] = True
        m[c0 + h - 1, 20:31] = True
        m[c0 + h // 2, 10:21] = True
    return m


def comb(cols=1024, rings=32, teeth_first=True, period=40):
    """Teeth (every other ring) then a spine (teeth_first: 15 merges per comb) or spine then teeth (no merge)."""
    m = np.zeros((cols, rings), bool)
    for c0 in range(0, cols - period, period):
        h = period - 4
        m[c0:c0 + h, 0::2] = True
        spine = c0 + h - 1 if teeth_first else c0
        m[spine, :] = True
    return m


def comb_maxmerge(cols=1024, rings=32, groups=None):
    """Groups of 3 stream rows (teeth / bar / background) plus a spine on ring 0 through every row: each group
    allocates rings/2 - 1 labels that the bar merges into the spine. Sized to stay just below 1023 labels."""
    m = np.zeros((cols, rings), bool)
    per = rings // 2 - 1
    g = groups if groups is not None else 1022 // per
    for i in range(g):
        y = 3 * i
        if y + 2 >= cols:
            break
        m[y, 0::2] = True
        m[y + 1, :] = True
    m[:3 * g, 0] = True
    return m


def checker(cols=1024, rings=32, n_cols=None):
    """Binary checkerboard (isolated pixels in 4-connectivity) on the first n_cols columns (all if None)."""
    yy, xx = np.mgrid[0:cols, 0:rings]
    m = ((yy + xx) % 2) == 0
    if n_cols is not None:
        m[n_cols:] = False
    return m


def fragments(n, cols=1024, rings=32):
    """Exactly n isolated single-pixel fragments (checkerboard order)."""
    m = checker(cols, rings)
    idx = np.flatnonzero(m.ravel())
    out = np.zeros(cols * rings, bool)
    out[idx[:n]] = True
    return out.reshape(cols, rings)


def full(cols=1024, rings=32):
    return np.ones((cols, rings), bool)


def wrap_join(cols=1024, rings=32):
    """Objects across the azimuth wrap (columns cols-1 <-> 0):
    A: rings 2-5, columns 1018..1023 + 0..5 (one object only through the wrap edge)
    B: a 'U' whose two arms meet only through the wrap: rings 10-11 at columns 1020..1023 and 0..3, plus rings
       14-15 at the same columns, and a bar on ring 12-13 only at column 0 -> two wrap links merge 3 pieces
    C: rings 20-24 spanning 1010..1023 + 0..10, also connected in-frame? no: pure wrap object, wide
    D: rings 26-27 at columns 1022..1023 + 0..1 with a range jump at the wrap (no up link) -> stays 2 objects
    E: rings 29-31 at columns 1022..1023 + 0..1: wrap union on ring 29, rings 30 and 31 then find equal roots
       (equal-root branch on the last ring)."""
    m = np.zeros((cols, rings), bool)
    r = np.zeros((cols, rings), np.uint32)
    m[cols - 6:, 2:6] = True; m[:6, 2:6] = True
    m[cols - 4:, 10:12] = True; m[:4, 10:12] = True
    m[cols - 4:, 14:16] = True; m[:4, 14:16] = True
    m[0, 12:14] = True
    m[cols - 14:, 20:25] = True; m[:11, 20:25] = True
    m[cols - 2:, 26:28] = True; m[:2, 26:28] = True
    m[cols - 2:, 29:32] = True; m[:2, 29:32] = True
    r[m] = R_OBST
    r[:2, 26:28] = 1300          # 2.6 m: ratio 0.77 < 0.967 -> no wrap link for D
    return r


def wrap_last_ring(cols=1024, rings=32):
    """One object whose two halves (columns 1020..1023 and 0..3) are joined ONLY through ring rings-1: the wrap
    union happens on the last ring of the wrap pass."""
    m = np.zeros((cols, rings), bool)
    m[cols - 4:, rings - 3:] = True
    m[:4, rings - 3:] = True
    r = np.where(m, R_OBST, 0).astype(np.uint32)
    r[:4, rings - 3:rings - 1] = 1300      # rings 29, 30: range jump -> no wrap link; ring 31 equal -> wrap link
    return r


def no_left_links(cols=1024, rings=32, n_cols=600):
    """All obstacle, range alternating 2.0 / 2.4 m along the rings: left links fail, up links pass ->
    one object per ring (32 objects of n_cols pixels)."""
    r = np.zeros((cols, rings), np.uint32)
    r[:n_cols, :] = np.where(np.arange(rings) % 2 == 0, 1000, 1200)[None, :]
    return r


def no_up_links(cols=1024, rings=32, n_cols=900):
    """All obstacle, range alternating 2.0 / 2.1 m along the azimuth: up links fail (ratio 0.952 < 0.967),
    left links pass -> one object per column (n_cols objects of 32 pixels)."""
    r = np.zeros((cols, rings), np.uint32)
    r[:n_cols, :] = np.where(np.arange(n_cols) % 2 == 0, 1000, 1050)[:, None]
    return r


def random_blobs(seed, cols=1024, rings=32, density=0.55, noise=0.04, n_cols=None):
    """Random binary mask with random multiplicative range noise (random link breaks) on the first n_cols
    columns (all if None)."""
    rng = np.random.default_rng(seed)
    m = rng.random((cols, rings)) < density
    if n_cols is not None:
        m[n_cols:] = False
    rr = (R_OBST * (1.0 + noise * rng.random((cols, rings)))).astype(np.uint32)
    return np.where(m, rr, 0).astype(np.uint32)


# 16 rings x 48 columns (row = column), found by a model-level hill-climb search (fully linked 4-connected mask):
# processing it needs a find of 4 hops, which saturates the core's 2-bit find-depth counter (f_dep == 3).
DEEP_FIND_4 = [
    "...#..#####.##.#",
    "..#.#..##.##...#",
    ".#..##....###.##",
    ".#.#.####.....#.",
    "#....#..#.....#.",
    ".....#.###.##.##",
    "##..###.#.#..#..",
    "##....####..####",
    "..#.####...#.###",
    "#...#...##.#.#..",
    "..###.##.#..####",
    "#.####..#.###...",
    "...##.#.##..##.#",
    ".###.###.###...#",
    "..##..#.....##..",
    ".#.###.##...#..#",
    "#.#.##........#.",
    "#......#.###.###",
    ".###..#.##.#####",
    "#...###...#####.",
    "#...#.#.#.....##",
    "#..#.###..##.##.",
    ".#.###.#........",
    "##...###.##.#...",
    ".##..#...###....",
    "###...##.#..###.",
    "...##...##.....#",
    ".##.##.#..####.#",
    "#..#..#.###.#..#",
    "...#..###...##.#",
    "..###.#.#.###.##",
    ".#.#..#...##.#.#",
    "########...#####",
    "####.###...#....",
    "..#.#.##..##.##.",
    ".###.#.##....###",
    "##.##..#...####.",
    "..#......####.##",
    ".#......###...##",
    "..###.#..##.##.#",
    "...######...##..",
    ".............##.",
    "##.#.#.#.#....#.",
    "#.####..##.#.#..",
    "#....###.#.###.#",
    ".#..#.#####.####",
    "##......##..#.#.",
    ".#....#.###.#..#",
]


def deep_find(cols=1024, rings=32):
    """DEEP_FIND_4 at columns 0..47, rings 0..15 (rest empty): a 4-hop find (first-hop compression after it)."""
    m = np.zeros((cols, rings), bool)
    for y, row in enumerate(DEEP_FIND_4):
        for x, ch in enumerate(row):
            m[y, x] = ch == "#"
    return m


def ground_tie(base_words, rings=32, every=3):
    """Ground-chain tie frame, meant for H_SENSOR = 0: every `every`-th column gets ranges 1, 2, 2 (2 mm units) on
    rings 0..2 over a simulator scene. Ring 0 seeds (rho 0, z -1), ring 1 is ground (rho 1, z -1), ring 2 repeats
    ring 1's (rho, z): d_rho == 0 and d_z == 0, so it is an OBSTACLE (chain needs d_rho > 0). Columns 1 mod 3 get
    ranges 1, 1 on rings 0..1 (tie with the seed itself)."""
    w = np.array(base_words, dtype=np.uint32).reshape(-1, rings).copy()
    for y in range(0, w.shape[0], every):
        w[y, 0:3] = (w[y, 0:3] & 0xFF0000) | np.array([1, 2, 2], np.uint32)
        if y + 1 < w.shape[0]:
            w[y + 1, 0:2] = (w[y + 1, 0:2] & 0xFF0000) | np.array([1, 1], np.uint32)
    return w


def as_range(p):
    """mask (bool) -> constant-range image; range arrays pass through."""
    p = np.asarray(p)
    return img(p) if p.dtype == bool else p.astype(np.uint32)


def catalogue(cols=1024, rings=32):
    """Name -> stream-order range image (cols, rings) of the stress set (non-overflowing ones)."""
    return {
        "spiral": as_range(spiral(cols, rings)),
        "nested_u": as_range(nested_u(cols, rings)),
        "nested_u_inv": as_range(nested_u(cols, rings, invert=True)),
        "w_shape": as_range(w_shape(cols, rings)),
        "comb_teeth_first": as_range(comb(cols, rings, True)),
        "comb_spine_first": as_range(comb(cols, rings, False)),
        "comb_maxmerge": as_range(comb_maxmerge(cols, rings)),
        "checker_window_1022": as_range(fragments(1022, cols, rings)),
        "fragments_1023_exact_capacity": as_range(fragments(1023, cols, rings)),
        "full_frame": as_range(full(cols, rings)),
        "wrap_join": wrap_join(cols, rings),
        "wrap_last_ring": wrap_last_ring(cols, rings),
        "deep_find4": as_range(deep_find(cols, rings)),
        "no_left_links": no_left_links(cols, rings),
        "no_up_links": no_up_links(cols, rings),
        "empty": np.zeros((cols, rings), np.uint32),
    }


def overflow_catalogue(cols=1024, rings=32):
    return {
        "fragments_1024_one_over": as_range(fragments(1024, cols, rings)),
        "checker_full_16384": as_range(checker(cols, rings)),
        "no_up_links_1024_rows": no_up_links(cols, rings, n_cols=cols),
    }


# ------------------------------------------------------------------------------------------- boundary frame
def boundary(cfg, seed=7, part="ground"):
    """Range image that hits the exact-equality corners of every front-end comparison (found by exhaustive search
    over the 16-bit range values with the bit-exact arithmetic of golden/rimg_model.py):
      seed   |z| == Z_TOL (both signs) and |z| == Z_TOL + 1
      chain  |dz|*1024 == d_rho*TAN exactly; d_rho == 0; z == Z_MAX_GND and z == Z_MAX_GND + 1 on a chain
      links  min*A == max*B exactly (left, up and wrap), and wrap pairs whose ratio passes the LEFT constants but
             fails the UP constants (catches a wrap test using the wrong constant pair)
    part="ground": columns 0..699 carry the ground cases; part="links": columns 0..99 and 1001..1023 carry the
    link cases (two frames, so that each stays below 1,023 fragments: equality means NO link, i.e. fragments).
    Returns (cols, rings) range image; boundary_hits() counts what was actually hit."""
    import sys as _s
    import os as _o
    _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.dirname(_o.path.abspath(__file__)))))
    from golden import rimg_model as M
    R, C = cfg.rings, cfg.cols
    cr, sr = M.ring_rom(R)
    rng = np.random.default_rng(seed)
    allr = np.arange(1, 65536, dtype=np.int64)
    rho_all = (allr[None, :] * cr[:, None]) >> 15                         # (R, 65535)
    z_all = ((allr[None, :] * sr[:, None]) >> 15) + cfg.h_sensor
    rt_all = rho_all * cfg.tan_alpha_q10
    img = np.zeros((C, R), np.int64)

    def pick(mask):
        idx = np.flatnonzero(mask)
        return int(allr[idx[rng.integers(len(idx))]]) if len(idx) else 0

    # ---- ground section
    for c in (range(0, 700) if part == "ground" else []):
        kind = c % 7
        k0 = int(rng.integers(0, 10))
        target = [cfg.z_tol, -cfg.z_tol, cfg.z_tol + 1, -(cfg.z_tol + 1)][kind % 4]
        r0 = pick(z_all[k0] == target)
        if not r0:
            continue
        img[c, k0] = r0
        if abs(target) > cfg.z_tol:
            continue                      # |z| = Z_TOL + 1: obstacle, no seed (the next ring may seed)
        prho, prt, pz = int(rho_all[k0, r0 - 1]), int(rt_all[k0, r0 - 1]), int(z_all[k0, r0 - 1])
        for k in range(k0 + 1, R):
            rho, z, rt = rho_all[k], z_all[k], rt_all[k]
            if kind == 4:
                m = (rho == prho)                                          # d_rho == 0
            elif kind == 5:
                m = (rho > prho) & (z == cfg.z_max_gnd + (k % 2)) & (np.abs(z - pz) * 1024 <= rt - prt)
                if not m.any():
                    m = (rho > prho) & (z == cfg.z_max_gnd + (k % 2))
            else:
                m = (rho > prho) & (np.abs(z - pz) * 1024 == rt - prt) & (z <= cfg.z_max_gnd)
            r = pick(m)
            if not r:
                continue
            img[c, k] = r
            g = (rho[r - 1] > prho) and (abs(int(z[r - 1]) - pz) * 1024 <= int(rt[r - 1]) - prt) and z[r - 1] <= cfg.z_max_gnd
            if g:
                prho, prt, pz = int(rho[r - 1]), int(rt[r - 1]), int(z[r - 1])

    # ---- link section: obstacles only (rings whose z stays outside [-Z_TOL, Z_TOL] for the chosen ranges)
    def obst_ok(k, r):
        return abs(int(z_all[k, r - 1])) > cfg.z_tol

    AL, BL, AU, BU = cfg.a_left, cfg.b_left, cfg.a_up, cfg.b_up
    link_cols = (list(range(0, 100)) + list(range(1001, C))) if part == "links" else []
    for c in link_cols:
        t = int(rng.integers(1, 6))
        for k in range(R):
            mode = (c + k) % 4
            if mode == 0 and k > 0 and img[c, k - 1]:
                # left equality with the previous ring: r_prev*A == r*B or the swapped orientation
                rp = int(img[c, k - 1])
                for cand in ((rp * AL) // BL, (rp * BL + AL - 1) // AL):
                    if 0 < cand < 65536 and min(rp, cand) * AL == max(rp, cand) * BL and obst_ok(k, cand):
                        img[c, k] = cand
                        break
            elif mode == 1 and c > 0 and img[c - 1, k]:
                ru = int(img[c - 1, k])
                for cand in ((ru * AU) // BU, (ru * BU + AU - 1) // AU):
                    if 0 < cand < 65536 and min(ru, cand) * AU == max(ru, cand) * BU and obst_ok(k, cand):
                        img[c, k] = cand
                        break
            if img[c, k] == 0:
                base = BL * BU * t if (BL * BU * t) < 65536 else 2889 * t
                cand = int(base * (1.0 + 0.02 * rng.integers(0, 3)))
                for _ in range(40):
                    if 0 < cand < 65536 and obst_ok(k, cand):
                        break
                    cand += 997
                if 0 < cand < 65536 and obst_ok(k, cand):
                    img[c, k] = cand
    # wrap pairs: ratio 0.92 (passes the left constants, fails the up constants) on even rings, equality on odd
    for k in (range(R) if part == "links" else []):
        r0 = int(img[0, k])
        if not r0:
            continue
        if k % 2 == 0:
            cand = int(r0 / 0.92)
        else:
            cand = (r0 * AU) // BU if (r0 * AU) % BU == 0 else (r0 * BU) // AU
        if 0 < cand < 65536 and obst_ok(k, cand):
            img[C - 1, k] = cand
    return img.astype(np.uint32)


def kerb_boundary(cfg, seed=11):
    """Range image for the v2.1 kerb rule (docs/spec_v2.md 4): every column has a ground seed (|z| <= Z_TOL) at a
    random ring k0, then ONE case ring whose slope test FAILS, so only the kerb rule can make it ground. The case
    ring is k0 + 1 (new ground base: the SC stage's 'new base' path) on even columns and k0 + 2 with ring k0 + 1
    empty (old base path) on odd columns. Cases (column // 2 % 12), with h = KERB_H, d = d_rho, dz = z - z_base:
      0 d == 0             1 d == 1             2 d == KERB_DRHO_MIN     3 d == KERB_DRHO_MIN - 1
      4 d == KERB_DRHO     5 d == KERB_DRHO + 1 6 dz == -h               7 dz == -(h + 1)
      8 dz == h            9 dz == h + 1        10 z == Z_MAX_GND        11 z == Z_MAX_GND + 1
    plus, on every 5th column, a second kerb-only step right after the case ring (must be rejected if the case
    was accepted: no consecutive kerb steps). Cases without an exact candidate on a column's ring are skipped."""
    import sys as _s
    import os as _o
    _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.dirname(_o.path.abspath(__file__)))))
    from golden import rimg_model as M
    R, C = cfg.rings, cfg.cols
    cr, sr = M.ring_rom(R)
    rng = np.random.default_rng(seed)
    allr = np.arange(1, 65536, dtype=np.int64)
    rho_all = (allr[None, :] * cr[:, None]) >> 15
    z_all = ((allr[None, :] * sr[:, None]) >> 15) + cfg.h_sensor
    rt_all = rho_all * cfg.tan_alpha_q10
    img = np.zeros((C, R), np.int64)
    h, dmin, dmax, zmax = cfg.kerb_h, cfg.kerb_drho_min, cfg.kerb_drho, cfg.z_max_gnd

    def pick(mask):
        idx = np.flatnonzero(mask)
        return int(allr[idx[rng.integers(len(idx))]]) if len(idx) else 0

    for c in range(0, min(C, 768)):
        case = (c // 2) % 12
        k0 = int(rng.integers(0, 12))
        seed_m = np.abs(z_all[k0]) <= cfg.z_tol
        if case in (10, 11):
            seed_m &= z_all[k0] >= zmax - h + 1          # close enough to Z_MAX_GND for one kerb step
        r0 = pick(seed_m)
        if not r0:
            continue
        img[c, k0] = r0
        prho, prt, pz = int(rho_all[k0, r0 - 1]), int(rt_all[k0, r0 - 1]), int(z_all[k0, r0 - 1])
        k = k0 + 1 + (c % 2)
        if k >= R:
            continue
        rho, z, rt = rho_all[k], z_all[k], rt_all[k]
        d, dz = rho - prho, z - pz
        fail = np.abs(dz) * 1024 > rt - prt                # slope test fails: only the kerb rule can accept
        inr = (d >= max(1, dmin)) & (d <= dmax)
        okz = (np.abs(dz) <= h) & (z <= zmax)
        m = {0: (d == 0) & okz & fail, 1: (d == 1) & okz & fail,
             2: (d == dmin) & okz & fail, 3: (d == dmin - 1) & okz & fail,
             4: (d == dmax) & okz & fail, 5: (d == dmax + 1) & okz & fail,
             6: inr & (dz == -h) & (z <= zmax) & fail, 7: inr & (dz == -(h + 1)) & (z <= zmax) & fail,
             8: inr & (dz == h) & (z <= zmax) & fail, 9: inr & (dz == h + 1) & (z <= zmax) & fail,
             10: inr & (np.abs(dz) <= h) & (z == zmax) & fail,
             11: inr & (np.abs(dz) <= h) & (z == zmax + 1) & fail}[case]
        r = pick(m)
        if not r:
            continue
        img[c, k] = r
        if c % 5 == 0 and k + 1 < R:
            p2rho, p2rt, p2z = int(rho[r - 1]), int(rt[r - 1]), int(z[r - 1])
            rho2, z2, rt2 = rho_all[k + 1], z_all[k + 1], rt_all[k + 1]
            m2 = ((rho2 - p2rho >= max(1, dmin)) & (rho2 - p2rho <= dmax) & (np.abs(z2 - p2z) <= h) & (z2 <= zmax)
                  & (np.abs(z2 - p2z) * 1024 > rt2 - p2rt))
            r2 = pick(m2)
            if r2:
                img[c, k + 1] = r2
    return img.astype(np.uint32)


def boundary_hits(img, cfg):
    """Count the exact-equality corners hit by a frame (uses the bit-exact model's quantities)."""
    import sys as _s
    import os as _o
    _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.dirname(_o.path.abspath(__file__)))))
    from golden import rimg_model as M
    fe = M.fe_frame(img, cfg)
    r = fe["r"]
    cr, sr = M.ring_rom(cfg.rings)
    rho = (r * cr[None, :]) >> 15
    z = ((r * sr[None, :]) >> 15) + cfg.h_sensor
    v = r > 0
    obst = fe["obst"].astype(bool)
    eqL = (np.minimum(r[:, 1:], r[:, :-1]) * cfg.a_left == np.maximum(r[:, 1:], r[:, :-1]) * cfg.b_left) & obst[:, 1:] & obst[:, :-1]
    eqU = (np.minimum(r[1:], r[:-1]) * cfg.a_up == np.maximum(r[1:], r[:-1]) * cfg.b_up) & obst[1:] & obst[:-1]
    w1, w0 = r[-1], r[0]
    mn, mx = np.minimum(w1, w0), np.maximum(w1, w0)
    wob = obst[-1] & obst[0]
    chain_eq = drho0 = 0
    rt = rho * cfg.tan_alpha_q10
    for c in range(r.shape[0]):
        have = False
        for k in range(r.shape[1]):
            if not r[c, k]:
                continue
            if have:
                chain_eq += int(rho[c, k] > prho and abs(int(z[c, k]) - pz) * 1024 == int(rt[c, k]) - prt)
                drho0 += int(rho[c, k] == prho)
            if fe["cls"][c, k] == 1:
                have, prho, prt, pz = True, int(rho[c, k]), int(rt[c, k]), int(z[c, k])
    return dict(chain_eq=chain_eq, drho0=drho0, seed_eq=int((v & (np.abs(z) == cfg.z_tol)).sum()), seed_eq_plus1=int((v & (np.abs(z) == cfg.z_tol + 1)).sum()),
                zmax_eq=int((v & (z == cfg.z_max_gnd)).sum()), zmax_plus1=int((v & (z == cfg.z_max_gnd + 1)).sum()),
                link_left_eq=int(eqL.sum()), link_up_eq=int(eqU.sum()),
                wrap_eq=int((wob & (mn * cfg.a_up == mx * cfg.b_up)).sum()),
                wrap_left_pass_up_fail=int((wob & (mn * cfg.a_left > mx * cfg.b_left) & ~(mn * cfg.a_up > mx * cfg.b_up)).sum()),
                obstacles=int(obst.sum()), ground=int((fe["cls"] == 1).sum()))
