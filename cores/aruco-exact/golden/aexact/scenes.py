"""Procedural test scenes (no downloaded data).

Markers come from cv2.aruco.generateImageMarker, get a white quiet zone, are warped
with a random perspective homography onto a cluttered background, then blurred,
noised and re-lit. Ground truth = ids + the 4 outer corners of the black border.
"""
import numpy as np
import cv2

DICTS = {
    "4x4_50": cv2.aruco.DICT_4X4_50,
    "6x6_250": cv2.aruco.DICT_6X6_250,
}


def get_dict(name):
    return cv2.aruco.getPredefinedDictionary(DICTS[name])


def _background(rng, H, W, kind=None):
    kind = kind if kind is not None else rng.integers(0, 4)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    g = rng.uniform(60, 200) + rng.uniform(-60, 60) * (xx / W) + rng.uniform(-60, 60) * (yy / H)
    img = g
    if kind >= 1:   # clutter: rectangles, lines, circles
        img = img.copy()
        for _ in range(rng.integers(5, 30)):
            col = float(rng.uniform(0, 255))
            t = rng.integers(0, 3)
            x0, y0 = int(rng.integers(0, W)), int(rng.integers(0, H))
            if t == 0:
                cv2.rectangle(img, (x0, y0), (x0 + int(rng.integers(3, W // 4)), y0 + int(rng.integers(3, H // 4))),
                              col, -1 if rng.random() < 0.6 else int(rng.integers(1, 4)))
            elif t == 1:
                cv2.line(img, (x0, y0), (int(rng.integers(0, W)), int(rng.integers(0, H))), col,
                         int(rng.integers(1, 4)))
            else:
                cv2.circle(img, (x0, y0), int(rng.integers(2, H // 6)), col, -1 if rng.random() < 0.5 else 2)
    if kind == 3:   # natural image texture from scikit-image bundled data
        try:
            from skimage import data
            src = [data.camera, data.coffee, data.astronaut, data.chelsea][rng.integers(0, 4)]()
            if src.ndim == 3:
                src = cv2.cvtColor(src, cv2.COLOR_RGB2GRAY)
            src = cv2.resize(src, (W, H), interpolation=cv2.INTER_AREA).astype(np.float32)
            a = rng.uniform(0.3, 0.8)
            img = a * src + (1 - a) * img
        except Exception:
            pass
    img = img + rng.normal(0, rng.uniform(0, 6), img.shape)
    return img


def natural_image(name, W, H):
    from skimage import data
    src = getattr(data, name)()
    if src.ndim == 3:
        src = cv2.cvtColor(src, cv2.COLOR_RGB2GRAY)
    return cv2.resize(src, (W, H), interpolation=cv2.INTER_AREA)


def _random_quad(rng, cx, cy, size, persp):
    ang = rng.uniform(0, 2 * np.pi)
    sq = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], np.float32) * size / 2
    R = np.array([[np.cos(ang), -np.sin(ang)], [np.sin(ang), np.cos(ang)]], np.float32)
    q = sq @ R.T
    q += rng.uniform(-persp, persp, q.shape).astype(np.float32) * size
    q += np.array([cx, cy], np.float32)
    return q.astype(np.float32)


def _quad_ok(q, others, W, H, margin=4):
    if q[:, 0].min() < margin or q[:, 1].min() < margin or q[:, 0].max() > W - 1 - margin or q[:, 1].max() > H - 1 - margin:
        return False
    if not cv2.isContourConvex(q.reshape(-1, 1, 2)):
        return False
    c = q.mean(0)
    r = np.linalg.norm(q - c, axis=1).max()
    for o in others:
        oc = o.mean(0)
        orr = np.linalg.norm(o - oc, axis=1).max()
        if np.linalg.norm(c - oc) < (r + orr) * 0.95:
            return False
    return True


def make_scene(seed, W=640, H=480, dict_name=None, n_markers=None, n_decoys=None,
               allow_border=False, max_persp=0.12):
    rng = np.random.default_rng(seed)
    dict_name = dict_name or ["4x4_50", "6x6_250"][seed % 2]
    d = get_dict(dict_name)
    ms = d.markerSize
    img = _background(rng, H, W)
    n_markers = int(rng.integers(1, 7)) if n_markers is None else n_markers
    n_decoys = int(rng.integers(0, 2)) if n_decoys is None else n_decoys
    placed, gt_ids, gt_corners = [], [], []
    nbits = ms + 2
    for k in range(n_markers + n_decoys):
        decoy = k >= n_markers
        for _try in range(40):
            size = rng.uniform(max(18, 0.05 * max(W, H)), 0.32 * min(W, H))
            q = _random_quad(rng, rng.uniform(0, W), rng.uniform(0, H), size, rng.uniform(0, max_persp))
            if _quad_ok(q, placed, W, H, margin=-50 if allow_border else 4):
                break
        else:
            continue
        cell = 8
        if decoy:
            bits = rng.integers(0, 2, (ms, ms)).astype(np.uint8) * 255
            tiny = np.zeros((nbits, nbits), np.uint8)
            tiny[1:-1, 1:-1] = bits
            mk = cv2.resize(tiny, (nbits * cell, nbits * cell), interpolation=cv2.INTER_NEAREST)
            mid = -1
        else:
            mid = int(rng.integers(0, d.bytesList.shape[0]))
            if mid in gt_ids:
                continue
            mk = cv2.aruco.generateImageMarker(d, mid, nbits * cell, borderBits=1)
        pad = cell
        tile = cv2.copyMakeBorder(mk, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)
        s0, s1 = pad - 0.5, pad + nbits * cell - 0.5
        src = np.array([[s0, s0], [s1, s0], [s1, s1], [s0, s1]], np.float32)
        Hm = cv2.getPerspectiveTransform(src, q)
        warped = cv2.warpPerspective(tile.astype(np.float32), Hm, (W, H), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_CONSTANT, borderValue=-1)
        mask = cv2.warpPerspective(np.ones_like(tile, np.float32), Hm, (W, H), flags=cv2.INTER_LINEAR)
        hi = rng.uniform(150, 255)
        lo = rng.uniform(0, 70)
        val = lo + (hi - lo) * (warped / 255.0)
        img = img * (1 - mask) + val * mask
        placed.append(q)
        if not decoy:
            gt_ids.append(mid)
            gt_corners.append(q)
    # photometric
    sig = rng.uniform(0, 1.3)
    if sig > 0.3:
        img = cv2.GaussianBlur(img, (0, 0), sig)
    img = img * rng.uniform(0.6, 1.2) + rng.uniform(-30, 30)
    img = img + rng.normal(0, rng.uniform(0, 5), img.shape)
    gray = np.clip(np.round(img), 0, 255).astype(np.uint8)
    return dict(gray=gray, dict_name=dict_name, ids=gt_ids, corners=gt_corners, seed=seed)
