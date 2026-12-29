"""Deterministic test-image corpus (no downloads).

Sources: scikit-image bundled images, sklearn bundled images, procedural
polygons / blobs / noise.  Every frame is uint8 grayscale.
"""
import numpy as np

SKI_NAMES = ["camera", "astronaut", "coffee", "chelsea", "rocket", "brick", "grass",
             "gravel", "text", "page", "checkerboard", "moon", "coins", "horse", "clock",
             "cat", "hubble_deep_field", "immunohistochemistry", "logo", "retina"]


def _to_gray(a):
    a = np.asarray(a)
    if a.dtype == bool:
        a = a.astype(np.uint8) * 255
    if a.ndim == 3:
        a = a[..., :3].astype(np.float64)
        a = (0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2])
    if a.dtype != np.uint8:
        a = np.asarray(a, np.float64)
        if a.max() <= 1.0:
            a = a * 255.0
        a = np.clip(np.round(a), 0, 255)
    return a.astype(np.uint8)


def base_images():
    """Dict name -> uint8 gray image (full resolution)."""
    import skimage.data as sd
    out = {}
    for n in SKI_NAMES:
        try:
            out[n] = _to_gray(getattr(sd, n)())
        except Exception:
            pass
    try:
        from sklearn.datasets import load_sample_images
        for name, im in zip(["china", "flower"], load_sample_images().images):
            out[name] = _to_gray(im)
    except Exception:
        pass
    return out


def procedural(kind, h, w, rng):
    import cv2
    if kind == "polygons":
        img = np.full((h, w), rng.integers(0, 256), np.uint8)
        for _ in range(rng.integers(3, 15)):
            n = rng.integers(3, 7)
            pts = np.stack([rng.integers(-w // 4, w + w // 4, n),
                            rng.integers(-h // 4, h + h // 4, n)], 1).astype(np.int32)
            cv2.fillPoly(img, [pts], int(rng.integers(0, 256)))
        return img
    if kind == "blobs":
        yy, xx = np.mgrid[0:h, 0:w]
        img = np.zeros((h, w))
        for _ in range(rng.integers(4, 20)):
            cx, cy = rng.uniform(0, w), rng.uniform(0, h)
            s = rng.uniform(1.5, max(2.0, min(h, w) / 6))
            img += rng.uniform(-1, 1) * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * s * s))
        img = (img - img.min()) / (np.ptp(img) + 1e-9) * 255
        return img.round().astype(np.uint8)
    if kind == "noise":
        return rng.integers(0, 256, (h, w), dtype=np.uint8)
    if kind == "sparse_noise":
        img = np.full((h, w), 128, np.uint8)
        m = rng.random((h, w)) < 0.05
        img[m] = rng.choice([0, 255], m.sum())
        return img
    if kind == "flat":
        return np.full((h, w), rng.integers(0, 256), np.uint8)
    if kind == "saturated":   # extreme 0/255 contrast stresses 9-bit d range
        return (rng.random((h, w)) < 0.5).astype(np.uint8) * 255
    raise ValueError(kind)


def frames(n, seed=1, min_hw=7, max_h=240, max_w=320, tiny_frac=0.1):
    """Yield n (name, uint8 HxW) frames: crops/rescales of bundled images,
    procedural images, and a fraction of tiny frames (7x7..16x16)."""
    import cv2
    rng = np.random.default_rng(seed)
    bases = base_images()
    names = sorted(bases)
    kinds = ["polygons", "blobs", "noise", "sparse_noise", "flat", "saturated"]
    out = []
    for i in range(n):
        r = rng.random()
        if r < tiny_frac:
            h, w = int(rng.integers(min_hw, 17)), int(rng.integers(min_hw, 17))
        else:
            h, w = int(rng.integers(16, max_h + 1)), int(rng.integers(16, max_w + 1))
        if r < tiny_frac or rng.random() < 0.3:
            k = kinds[int(rng.integers(len(kinds)))]
            img = procedural(k, h, w, rng)
            nm = f"{k}_{i}"
        else:
            b = names[int(rng.integers(len(names)))]
            src = bases[b]
            sc = rng.uniform(0.25, 1.0)
            src = cv2.resize(src, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
            H, W = src.shape
            h, w = min(h, H), min(w, W)
            y0, x0 = int(rng.integers(0, H - h + 1)), int(rng.integers(0, W - w + 1))
            img = np.ascontiguousarray(src[y0:y0 + h, x0:x0 + w])
            if rng.random() < 0.2:
                img = np.clip(img.astype(np.int32) + rng.normal(0, 8, img.shape), 0, 255).astype(np.uint8)
            nm = f"{b}_{i}"
        out.append((nm, img))
    return out
