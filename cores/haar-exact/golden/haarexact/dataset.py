"""Deterministic synthetic dataset for the G1 golden-vs-OpenCV verification.

Only data packaged with scikit-image is used (no downloads).  Every operation is
deterministic (numpy Generator with a fixed seed, single-threaded-safe cv2 ops),
so make_dataset(w, h, n, seed) always returns the same images.

Composition for n=300 (the remainder after the fixed groups are synthetic scenes):
    24 photos, 5 flat, 4 micro-noise, 8 noise, 12 low-contrast faces, 247 scenes.
"""
import hashlib
import os

import numpy as np

# Astronaut face box in the 512x512 gray astronaut (rows 60..180, cols 160..260).
# OpenCV detects the face at (177, 66, 95, 95) on the full image, i.e. inside this box,
# and also detects the crop pasted alone on a flat background at scales 0.5..1.5.
ASTRO_FACE_BOX = (160, 60, 260, 180)   # x0, y0, x1, y1

_PHOTO_NAMES = ['astronaut', 'camera', 'coffee', 'chelsea', 'coins', 'moon', 'page', 'text',
                'rocket', 'horse', 'brick', 'grass', 'gravel', 'clock', 'cell',
                'hubble_deep_field', 'immunohistochemistry', 'retina', 'colorwheel',
                'shepp_logan_phantom']


def _cv2():
    import cv2
    return cv2


def _to_gray_u8(im):
    cv2 = _cv2()
    im = np.asarray(im)
    if im.dtype == bool:
        im = im.astype(np.uint8) * 255
    elif im.dtype != np.uint8:
        im = np.clip(np.rint(im.astype(np.float64) * (255.0 if im.max() <= 1.0 else 1.0)), 0, 255).astype(np.uint8)
    if im.ndim == 3:
        if im.shape[2] == 4:
            im = im[:, :, :3]
        im = cv2.cvtColor(np.ascontiguousarray(im), cv2.COLOR_RGB2GRAY)
    return np.ascontiguousarray(im)


_CACHE = {}


def base_photos():
    """dict name -> gray uint8 image (packaged skimage data only)."""
    if 'photos' not in _CACHE:
        import skimage.data as D
        out = {}
        for n in _PHOTO_NAMES:
            out[n] = _to_gray_u8(getattr(D, n)())
        _CACHE['photos'] = out
    return _CACHE['photos']


def astronaut_face():
    x0, y0, x1, y1 = ASTRO_FACE_BOX
    return base_photos()['astronaut'][y0:y1, x0:x1].copy()


def lfw_faces():
    """The 100 face images (25x25) of skimage's lfw_subset (the other 100 are non-faces)."""
    if 'lfw' not in _CACHE:
        import skimage.data as D
        a = D.lfw_subset()[:100]
        _CACHE['lfw'] = [np.clip(np.rint(f * 255.0), 0, 255).astype(np.uint8) for f in a]
    return _CACHE['lfw']


def fit(img, w, h, crop=None):
    """Crop (x0,y0,x1,y1 in relative units, default: centred to the target aspect) then INTER_AREA."""
    cv2 = _cv2()
    H, W = img.shape
    if crop is None:
        ar = w / h
        if W / H > ar:
            cw = int(round(H * ar))
            x0 = (W - cw) // 2
            img = img[:, x0:x0 + cw]
        else:
            ch = int(round(W / ar))
            y0 = (H - ch) // 2
            img = img[y0:y0 + ch, :]
    else:
        x0, y0, x1, y1 = crop
        img = img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]
    interp = cv2.INTER_AREA if (img.shape[1] >= w and img.shape[0] >= h) else cv2.INTER_LINEAR
    return np.ascontiguousarray(cv2.resize(img, (w, h), interpolation=interp))


def _u8(a):
    return np.clip(np.rint(a), 0, 255).astype(np.uint8)


def _photo_set(w, h):
    P = base_photos()
    out = [('photo_' + n, fit(P[n], w, h)) for n in _PHOTO_NAMES]
    extra = [('photo_astronaut_flip', fit(P['astronaut'][:, ::-1], w, h)),
             ('photo_astronaut_crop', fit(P['astronaut'], w, h, (0.15, 0.0, 0.75, 0.6))),
             ('photo_coffee_flip', fit(P['coffee'][::-1, :], w, h)),
             ('photo_chelsea_crop', fit(P['chelsea'], w, h, (0.2, 0.1, 0.8, 0.9)))]
    return (out + extra)[:24]


def _gradient(rng, w, h):
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    a = rng.uniform(-1, 1, 2)
    g = a[0] * xx / w + a[1] * yy / h
    g = (g - g.min()) / max(g.max() - g.min(), 1e-9)
    lo, hi = sorted(rng.uniform(0, 255, 2))
    return lo + (hi - lo) * g


def _checker(rng, w, h):
    p = int(rng.integers(2, 40))
    yy, xx = np.mgrid[0:h, 0:w]
    a, b = rng.uniform(0, 255, 2)
    return np.where(((xx // p) + (yy // p)) % 2 == 0, a, b).astype(np.float64)


def _noise_bg(rng, w, h):
    cv2 = _cv2()
    n = rng.normal(128, rng.uniform(5, 60), (h, w))
    s = rng.uniform(0, 4)
    if s > 0.3:
        n = cv2.GaussianBlur(n, (0, 0), s)
    return n


def _photo_bg(rng, w, h, photos):
    _, im = photos[int(rng.integers(len(photos)))]
    if rng.random() < 0.5:
        im = im[:, ::-1]
    return im.astype(np.float64)


def _face_patch(rng, fw):
    """Return a float face patch of width fw (astronaut crop or an LFW face)."""
    cv2 = _cv2()
    if rng.random() < 0.55:
        f = astronaut_face()
        fh = int(round(fw * f.shape[0] / f.shape[1]))
    else:
        lf = lfw_faces()
        f = lf[int(rng.integers(len(lf)))]
        fh = fw
    if rng.random() < 0.5:
        f = f[:, ::-1]
    fh = max(fh, 1)
    interp = cv2.INTER_AREA if fw < f.shape[1] else cv2.INTER_LINEAR
    return cv2.resize(np.ascontiguousarray(f), (fw, fh), interpolation=interp).astype(np.float64)


def _paste(dst, patch, x, y):
    H, W = dst.shape
    ph, pw = patch.shape
    x0, y0 = max(x, 0), max(y, 0)
    x1, y1 = min(x + pw, W), min(y + ph, H)
    if x1 <= x0 or y1 <= y0:
        return
    dst[y0:y1, x0:x1] = patch[y0 - y:y1 - y, x0 - x:x1 - x]


def _scene(rng, w, h, photos):
    cv2 = _cv2()
    kind = int(rng.integers(5))
    if kind == 0:
        bg = _gradient(rng, w, h)
    elif kind == 1:
        bg = _checker(rng, w, h)
    elif kind == 2:
        bg = _noise_bg(rng, w, h)
    elif kind == 3:
        bg = np.full((h, w), rng.uniform(0, 255))
    else:
        bg = _photo_bg(rng, w, h, photos)
    img = bg.copy()
    nf = int(rng.integers(1, 7))
    m = min(w, h)
    for _ in range(nf):
        fw = int(round(m * rng.uniform(0.08, 0.85)))
        fw = max(fw, 20)
        f = _face_patch(rng, fw)
        ph, pw = f.shape
        # some faces partly outside the frame
        x = int(rng.integers(-pw // 3, max(w - 2 * pw // 3, -pw // 3 + 1)))
        y = int(rng.integers(-ph // 3, max(h - 2 * ph // 3, -ph // 3 + 1)))
        _paste(img, f, x, y)
    # photometric jitter
    img = img * rng.uniform(0.5, 1.4) + rng.uniform(-50, 50)
    if rng.random() < 0.4:
        img = cv2.GaussianBlur(img, (0, 0), rng.uniform(0.4, 2.0))
    if rng.random() < 0.5:
        img = img + rng.normal(0, rng.uniform(0.5, 10), img.shape)
    if rng.random() < 0.5:
        g = rng.uniform(0.6, 1.6)
        img = 255.0 * (np.clip(img, 0, 255) / 255.0) ** g
    return _u8(img)


def _lowc_face(rng, w, h, target_std):
    """Astronaut face scaled so that the face crop std == target_std, on a flat background."""
    cv2 = _cv2()
    f = astronaut_face().astype(np.float64)
    m = min(w, h)
    fw = int(round(m * rng.uniform(0.3, 0.8)))
    fh = int(round(fw * f.shape[0] / f.shape[1]))
    fr = cv2.resize(f, (fw, fh), interpolation=cv2.INTER_AREA)
    mu, sd = fr.mean(), fr.std()
    base = rng.uniform(60, 190)
    fr = base + (fr - mu) * (target_std / sd)
    img = np.full((h, w), base)
    _paste(img, fr, int(rng.integers(0, max(w - fw, 1))), int(rng.integers(0, max(h - fh, 1))))
    return _u8(img)


LOWC_STDS = [4.0, 6.0, 8.0, 9.0, 9.5, 9.9, 10.1, 10.5, 11.0, 12.0, 15.0, 20.0]


def make_dataset(w, h, n=300, seed=20261209):
    """Return a list of (name, uint8 HxW image)."""
    cv2 = _cv2()
    rng = np.random.default_rng([seed, w, h])
    photos = _photo_set(w, h)
    out = list(photos)
    for v in (0, 255, 128, 37, 200):
        out.append(('flat_%d' % v, np.full((h, w), v, np.uint8)))
    for i, (v, a) in enumerate([(128, 1), (37, 2), (200, 3), (100, 5)]):
        out.append(('micro_%d_pm%d' % (v, a), _u8(v + rng.integers(-a, a + 1, (h, w)))))
    for i in range(2):
        out.append(('noise_uniform_%d' % i, rng.integers(0, 256, (h, w)).astype(np.uint8)))
    for i in range(2):
        out.append(('noise_gauss_%d' % i, _u8(rng.normal(128, 20 + 30 * i, (h, w)))))
    for i in range(2):
        sp = np.full((h, w), 128, np.uint8)
        r = rng.random((h, w))
        p = 0.05 + 0.15 * i
        sp[r < p / 2] = 0
        sp[r > 1 - p / 2] = 255
        out.append(('noise_saltpepper_%d' % i, sp))
    for i in range(2):
        nb = rng.normal(128, 60, (h, w))
        out.append(('noise_blurred_%d' % i, _u8(cv2.GaussianBlur(nb, (0, 0), 1.0 + 2.0 * i))))
    for s in LOWC_STDS:
        out.append(('lowc_face_std%.1f' % s, _lowc_face(rng, w, h, s)))
    k = 0
    while len(out) < n:
        out.append(('scene_%03d' % k, _scene(rng, w, h, photos)))
        k += 1
    out = out[:n]
    for name, im in out:
        assert im.dtype == np.uint8 and im.shape == (h, w), name
    return out


TINY_SIZES = [(24, 24), (25, 24), (24, 25), (23, 40), (24, 30), (30, 24)]


def stress_patterns(w, h, seed=7):
    """Corner-case frames: (name, uint8 image).  Tiny frames have their own sizes."""
    cv2 = _cv2()
    rng = np.random.default_rng([seed, w, h])
    out = [('stress_black', np.zeros((h, w), np.uint8)),
           ('stress_white', np.full((h, w), 255, np.uint8)),
           ('stress_flat_128', np.full((h, w), 128, np.uint8))]
    yy, xx = np.mgrid[0:h, 0:w]
    for p in (1, 2, 3, 4, 8, 12, 24, 37):
        out.append(('stress_checker_p%d' % p, np.where(((xx // p) + (yy // p)) % 2 == 0, 0, 255).astype(np.uint8)))
    out.append(('stress_noise', rng.integers(0, 256, (h, w)).astype(np.uint8)))
    f = astronaut_face()
    for tw in (30, 40, 50, 64):
        th = int(round(tw * f.shape[0] / f.shape[1]))
        t = cv2.resize(f, (tw, th), interpolation=cv2.INTER_AREA)
        reps = (-(-h // th), -(-w // tw))
        out.append(('stress_manyfaces_%d' % tw, np.ascontiguousarray(np.tile(t, reps)[:h, :w])))
    for (tw, th) in TINY_SIZES:
        out.append(('tiny_face_%dx%d' % (tw, th), np.ascontiguousarray(
            cv2.resize(f, (tw, th), interpolation=cv2.INTER_AREA))))
        out.append(('tiny_noise_%dx%d' % (tw, th), rng.integers(0, 256, (th, tw)).astype(np.uint8)))
    return out


def _src_hash():
    return hashlib.sha256(open(__file__, 'rb').read()).hexdigest()[:12]


def cache_path(w, h, root):
    return os.path.join(root, 'ds_%dx%d_%s.npz' % (w, h, _src_hash()))


def get_dataset(w, h, root=None):
    """make_dataset(w, h) cached as build/data/ds_<w>x<h>_<srchash>.npz (stale caches are ignored)."""
    if root is None:
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'build', 'data')
    root = os.path.abspath(root)
    p = cache_path(w, h, root)
    if os.path.exists(p):
        z = np.load(p)
        names = [str(s) for s in z['names']]
        return [(n, z['img_%d' % i]) for i, n in enumerate(names)]
    ds = make_dataset(w, h)
    os.makedirs(root, exist_ok=True)
    tmp = '%s.%d.part.npz' % (p[:-4], os.getpid())
    np.savez_compressed(tmp, names=np.array([n for n, _ in ds]), **{'img_%d' % i: im for i, (_, im) in enumerate(ds)})
    os.replace(tmp, p)
    return ds


if __name__ == '__main__':
    # python -m haarexact.dataset [root]: build the cached datasets (320x240 and 640x480)
    import sys
    r = sys.argv[1] if len(sys.argv) > 1 else None
    for wh in ((320, 240), (640, 480)):
        d = get_dataset(*wh, root=r)
        print('dataset %dx%d: %d images -> %s' % (wh[0], wh[1], len(d), cache_path(wh[0], wh[1], os.path.abspath(
            r or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'build', 'data')))))
