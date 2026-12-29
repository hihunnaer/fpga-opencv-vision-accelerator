"""Synthetic rotating-LiDAR simulator for the v2.0 range-image front end (docs/spec_v2.md 2).

Fixed seeds, numpy only, no downloads.

Sensor: RINGS rings evenly spaced in elevation from -25 to +15 deg, COLS azimuth steps over 360 deg
(column j looks at azimuth 2*pi*j/COLS, j = 0 along +x, counter-clockwise), mounted H_SENSOR m above the
ground at the origin. Range noise N(0, 2 cm), 3 % random dropout, maximum range 100 m. Range is quantised to
2 mm units (0 = no return).

Scene: gently sloped ground plane z = sx*x + sy*y (|sx|, |sy| <= 1.5 %) with a kerb: a sidewalk raised by
kerb_h on the far side of the line y = kerb_y (one side of the road); cars (oriented boxes), pedestrians
(small boxes), poles and trees (vertical cylinders; a tree is a trunk + a crown cylinder with the same id) and
walls (long thin boxes).

Ground truth per pixel: gt_ground (ray hit the ground or the kerb), gt_obj (object id >= 1 of the object hit,
0 otherwise). A pixel dropped by the dropout or beyond max range keeps its ground truth but range 0.
"""
import math

import numpy as np

RINGS = 32
COLS = 1024
H_SENSOR = 1.73          # m
ELEV_MIN, ELEV_MAX = -25.0, 15.0
NOISE_SIGMA = 0.02       # m
DROPOUT = 0.03
MAX_RANGE = 100.0        # m
UNIT = 0.002             # m per range LSB

KIND_CAR, KIND_PED, KIND_POLE, KIND_TREE, KIND_WALL = 1, 2, 3, 4, 5
KIND_NAMES = {KIND_CAR: "car", KIND_PED: "pedestrian", KIND_POLE: "pole", KIND_TREE: "tree", KIND_WALL: "wall"}
INTENSITY = {0: 30, KIND_CAR: 160, KIND_PED: 90, KIND_POLE: 200, KIND_TREE: 70, KIND_WALL: 120}


def elevations_deg(rings=RINGS):
    return np.linspace(ELEV_MIN, ELEV_MAX, rings)


def azimuths_rad(cols=COLS):
    return 2.0 * np.pi * np.arange(cols) / cols


def ray_dirs(rings=RINGS, cols=COLS):
    """Unit direction per pixel, shape (rings, cols, 3); row index = ring, column index = azimuth."""
    th = np.deg2rad(elevations_deg(rings))[:, None]
    ph = azimuths_rad(cols)[None, :]
    return np.stack([np.cos(th) * np.cos(ph), np.cos(th) * np.sin(ph), np.sin(th) * np.ones_like(ph)], axis=-1)


# ---------------------------------------------------------------------------------------------- scene
class Scene:
    def __init__(self, sx, sy, kerb_y, kerb_h, kerb_side):
        self.sx, self.sy = sx, sy
        self.kerb_y, self.kerb_h, self.kerb_side = kerb_y, kerb_h, kerb_side
        self.prims = []      # (obj_id, kind, 'box'|'cyl', params)
        self.objects = {}    # obj_id -> dict(kind, name, center)

    def ground_z(self, x, y):
        raised = (self.kerb_side * (y - self.kerb_y)) > 0
        return self.sx * x + self.sy * y + np.where(raised, self.kerb_h, 0.0)

    def add_box(self, oid, kind, cx, cy, yaw, lx, ly, h, z0=None):
        if z0 is None:
            z0 = float(self.ground_z(np.array(cx), np.array(cy))) - 0.05
        self.prims.append((oid, kind, "box", (cx, cy, yaw, lx / 2.0, ly / 2.0, z0, z0 + h + 0.05)))
        self.objects.setdefault(oid, dict(kind=kind, name=KIND_NAMES[kind], center=(cx, cy)))

    def add_cyl(self, oid, kind, cx, cy, r, z0, z1):
        self.prims.append((oid, kind, "cyl", (cx, cy, r, z0, z1)))
        self.objects.setdefault(oid, dict(kind=kind, name=KIND_NAMES[kind], center=(cx, cy)))


def _footprint_ok(placed, cx, cy, rad, min_gap):
    if math.hypot(cx, cy) < rad + 3.0:
        return False
    return all(math.hypot(cx - px, cy - py) >= rad + pr + min_gap for px, py, pr in placed)


def make_scene(seed, wrap_car=None, n_cars=None, moving_car_x=None):
    """Random street scene. wrap_car: True puts a car straddling azimuth 0 (columns 0 and COLS-1);
    None decides from the seed. moving_car_x: if given, a car at (moving_car_x, -1.8) driving along x
    (used for the GIF sequence; the rest of the scene stays fixed for a given seed)."""
    rng = np.random.default_rng(seed)
    sx, sy = rng.uniform(-0.015, 0.015, 2)
    kerb_side = 1 if rng.random() < 0.5 else -1
    kerb_y = kerb_side * rng.uniform(5.0, 7.5)
    sc = Scene(sx, sy, kerb_y, rng.uniform(0.10, 0.16), kerb_side)
    placed = []
    oid = 1
    if wrap_car is None:
        wrap_car = rng.random() < 0.5

    def road_y():
        return rng.uniform(-abs(kerb_y) + 1.5, abs(kerb_y) - 1.5)

    def walk_y():
        return kerb_side * rng.uniform(abs(kerb_y) + 0.8, abs(kerb_y) + 3.5)

    if moving_car_x is not None:
        sc.add_box(oid, KIND_CAR, moving_car_x, -kerb_side * 1.8, 0.0, 4.5, 1.8, 1.5)
        placed.append((moving_car_x, -kerb_side * 1.8, 2.5)); oid += 1
    if wrap_car:
        cx, cy = rng.uniform(8.0, 18.0), rng.uniform(-0.4, 0.4)
        sc.add_box(oid, KIND_CAR, cx, cy, rng.uniform(-0.15, 0.15), 4.5, 1.8, 1.5)
        placed.append((cx, cy, 2.5)); oid += 1
    nc = int(rng.integers(3, 8)) if n_cars is None else n_cars
    for _ in range(200):
        if nc == 0:
            break
        cx, cy = rng.uniform(-45, 45), road_y()
        if _footprint_ok(placed, cx, cy, 2.5, 1.0):
            sc.add_box(oid, KIND_CAR, cx, cy, rng.uniform(-0.2, 0.2) + (math.pi if rng.random() < 0.3 else 0.0),
                       rng.uniform(4.0, 4.8), rng.uniform(1.7, 1.9), rng.uniform(1.4, 1.7))
            placed.append((cx, cy, 2.5)); oid += 1; nc -= 1
    for kind, lo, hi in ((KIND_PED, 2, 7), (KIND_POLE, 3, 7), (KIND_TREE, 2, 5)):
        n = int(rng.integers(lo, hi))
        for _ in range(200):
            if n == 0:
                break
            cx = rng.uniform(-40, 40)
            cy = walk_y() if (kind != KIND_PED or rng.random() < 0.7) else road_y()
            rad = {KIND_PED: 0.4, KIND_POLE: 0.2, KIND_TREE: 1.6}[kind]
            if not _footprint_ok(placed, cx, cy, rad, 1.0):
                continue
            gz = float(sc.ground_z(np.array(cx), np.array(cy)))
            if kind == KIND_PED:
                sc.add_box(oid, kind, cx, cy, rng.uniform(0, math.pi), rng.uniform(0.4, 0.6), rng.uniform(0.3, 0.5),
                           rng.uniform(1.55, 1.9))
            elif kind == KIND_POLE:
                sc.add_cyl(oid, kind, cx, cy, rng.uniform(0.08, 0.15), gz - 0.05, gz + rng.uniform(3.5, 7.0))
            else:
                tr = rng.uniform(1.8, 2.6)
                sc.add_cyl(oid, kind, cx, cy, rng.uniform(0.15, 0.25), gz - 0.05, gz + tr + 0.1)
                sc.add_cyl(oid, kind, cx, cy, rng.uniform(1.0, 1.6), gz + tr, gz + tr + rng.uniform(2.0, 3.5))
            placed.append((cx, cy, rad)); n -= 1; oid += 1
    for _ in range(int(rng.integers(1, 3))):
        for _ in range(100):
            cx = rng.uniform(-35, 35)
            cy = kerb_side * rng.uniform(abs(kerb_y) + 4.5, abs(kerb_y) + 9.0)
            ln = rng.uniform(8.0, 20.0)
            if _footprint_ok(placed, cx, cy, ln / 2, 1.0):
                sc.add_box(oid, KIND_WALL, cx, cy, rng.uniform(-0.05, 0.05), ln, 0.3, rng.uniform(2.0, 4.0))
                placed.append((cx, cy, ln / 2)); oid += 1
                break
    return sc


# ---------------------------------------------------------------------------------------------- ray casting
def _hit_box(o, d, p):
    cx, cy, yaw, hx, hy, z0, z1 = p
    c, s = math.cos(yaw), math.sin(yaw)
    ox, oy = o[0] - cx, o[1] - cy
    lox, loy = c * ox + s * oy, -s * ox + c * oy
    ldx = c * d[..., 0] + s * d[..., 1]
    ldy = -s * d[..., 0] + c * d[..., 1]
    ldz = d[..., 2]
    tn = np.full(ldx.shape, -np.inf)
    tf = np.full(ldx.shape, np.inf)
    for oo, dd, lo, hi in ((lox, ldx, -hx, hx), (loy, ldy, -hy, hy), (o[2], ldz, z0, z1)):
        with np.errstate(divide="ignore", invalid="ignore"):
            t1 = (lo - oo) / dd
            t2 = (hi - oo) / dd
        par = dd == 0
        inside = (oo >= lo) & (oo <= hi)
        a = np.where(par, np.where(inside, -np.inf, np.inf), np.minimum(t1, t2))
        b = np.where(par, np.where(inside, np.inf, -np.inf), np.maximum(t1, t2))
        tn = np.maximum(tn, a)
        tf = np.minimum(tf, b)
    hit = (tn <= tf) & (tn > 0)
    return np.where(hit, tn, np.inf)


def _hit_cyl(o, d, p):
    cx, cy, r, z0, z1 = p
    ox, oy = o[0] - cx, o[1] - cy
    a = d[..., 0] ** 2 + d[..., 1] ** 2
    b = 2 * (ox * d[..., 0] + oy * d[..., 1])
    c = ox * ox + oy * oy - r * r
    disc = b * b - 4 * a * c
    with np.errstate(invalid="ignore", divide="ignore"):
        t = (-b - np.sqrt(disc)) / (2 * a)
    z = o[2] + t * d[..., 2]
    side = np.where((disc >= 0) & (a > 0) & (t > 0) & (z >= z0) & (z <= z1), t, np.inf)
    with np.errstate(invalid="ignore", divide="ignore"):
        tc = (z1 - o[2]) / d[..., 2]
    px, py = ox + tc * d[..., 0], oy + tc * d[..., 1]
    cap = np.where((d[..., 2] < 0) & (tc > 0) & (px * px + py * py <= r * r), tc, np.inf)
    return np.minimum(side, cap)


def _hit_ground(sc, o, d):
    den = sc.sx * d[..., 0] + sc.sy * d[..., 1] - d[..., 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        t_lo = (o[2]) / den
        t_hi = (o[2] - sc.kerb_h) / den
    best = np.full(den.shape, np.inf)
    for t, raised in ((t_lo, False), (t_hi, True)):
        y = o[1] + t * d[..., 1]
        side = (sc.kerb_side * (y - sc.kerb_y)) > 0
        ok = (den > 0) & (t > 0) & (side == raised)
        best = np.minimum(best, np.where(ok, t, np.inf))
    with np.errstate(divide="ignore", invalid="ignore"):
        tk = (sc.kerb_y - o[1]) / d[..., 1]
    xk = o[0] + tk * d[..., 0]
    zk = o[2] + tk * d[..., 2]
    zl = sc.sx * xk + sc.sy * sc.kerb_y
    face = (tk > 0) & (zk >= zl) & (zk <= zl + sc.kerb_h)
    return np.minimum(best, np.where(face, tk, np.inf))


def render(sc, seed, rings=RINGS, cols=COLS, noise=NOISE_SIGMA, dropout=DROPOUT, max_range=MAX_RANGE):
    """Returns dict(range_q (rings, cols) uint16 [2 mm, 0 = no return], intensity uint8, gt_ground bool,
    gt_obj int32, true_range float m)."""
    rng = np.random.default_rng(10_000_019 + seed)
    d = ray_dirs(rings, cols)
    o = np.array([0.0, 0.0, H_SENSOR])
    t_best = _hit_ground(sc, o, d)
    gt_obj = np.zeros(t_best.shape, np.int32)
    kind = np.zeros(t_best.shape, np.int32)
    for oid, k, shape, p in sc.prims:
        t = _hit_box(o, d, p) if shape == "box" else _hit_cyl(o, d, p)
        closer = t < t_best
        t_best = np.where(closer, t, t_best)
        gt_obj = np.where(closer, oid, gt_obj)
        kind = np.where(closer, k, kind)
    hit = np.isfinite(t_best)
    gt_ground = hit & (gt_obj == 0)
    r = t_best + rng.normal(0.0, noise, t_best.shape)
    valid = hit & (t_best <= max_range) & (rng.random(t_best.shape) >= dropout) & (r > 0)
    q = np.where(valid, np.clip(np.rint(np.where(valid, r, 0) / UNIT), 1, 65535), 0).astype(np.uint16)
    inten = np.array([INTENSITY.get(int(k), 30) for k in range(6)])[kind]
    inten = np.clip(inten + rng.normal(0, 12, inten.shape), 0, 255).astype(np.uint8)
    inten = np.where(valid, inten, 0).astype(np.uint8)
    return dict(range_q=q, intensity=inten, gt_ground=gt_ground, gt_obj=np.where(hit, gt_obj, 0),
                true_range=np.where(hit, t_best, 0.0))


def scan(seed, **kw):
    """make_scene + render with the same seed. Returns (scene, frame dict)."""
    sc = make_scene(seed, **{k: v for k, v in kw.items() if k in ("wrap_car", "n_cars", "moving_car_x")})
    fr = render(sc, seed, **{k: v for k, v in kw.items() if k not in ("wrap_car", "n_cars", "moving_car_x")})
    return sc, fr


def to_stream(range_q, intensity):
    """Transpose to the AXI4-Stream video order of docs/spec_v2.md 3: one stream row = one azimuth column
    (RINGS beats, ring 0 first), COLS rows. Returns uint32 TDATA words {intensity[7:0], range[15:0]}
    in stream order (shape (cols, rings))."""
    return ((intensity.astype(np.uint32) << 16) | range_q.astype(np.uint32)).T.copy()


if __name__ == "__main__":
    for s in range(3):
        sc, fr = scan(s)
        q = fr["range_q"]
        print(f"seed {s}: objects {len(sc.objects)}, valid {np.mean(q > 0):.3f}, ground {fr['gt_ground'].mean():.3f}, "
              f"obj px {(fr['gt_obj'] > 0).sum()}, wrap obj in col0&col{COLS-1}: "
              f"{sorted(set(fr['gt_obj'][:, 0]) & set(fr['gt_obj'][:, -1]) - {0})}")
