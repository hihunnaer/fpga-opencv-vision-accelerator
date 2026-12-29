"""Bit-exact integer reference ("digital twin") of the camera ISP RTL.

Every stage is an int64 NumPy function; the chain is their composition.
All arithmetic is done on int64 arrays (NumPy-2 weak-scalar promotion would
silently wrap uint8/uint16 arithmetic), and every stage asserts its dtype.

Conventions
-----------
* Frames are (H, W) int64 arrays in raster order (row y, column x).
* CFA_PHASE: 0 RGGB, 1 GRBG, 2 GBRG, 3 BGGR.  With ry = (y ^ (phase>>1)) & 1
  and rx = (x ^ phase) & 1 the RGGB-relative site is (ry, rx):
  (0,0)=R, (0,1)=Gr (G on an R row), (1,0)=Gb (G on a B row), (1,1)=B.
* BL[] is indexed by CFA *position* p = ((y&1)<<1) | (x&1) (not by colour).
* WB_GAIN[] is indexed by colour 0=R, 1=G, 2=B (u4.8).
* CCM is row-major c[i][j] s16 Q10 (i = output channel R,G,B).
* Windows are 5x5 with reflect-101 borders (== np.pad(mode='reflect'),
  which also handles frames of width/height 2 by repeated reflection).
  Reflect-101 preserves the CFA parity of every tap.
"""
from __future__ import annotations

import numpy as np

I64 = np.int64
SITE_R, SITE_GR, SITE_GB, SITE_B = 0, 1, 2, 3
# colour of each RGGB-relative site
SITE_COLOUR = np.array([0, 1, 1, 2], dtype=I64)

STAGES = ("blc", "lsc", "dpc", "wb", "demosaic", "ccm", "gamma", "csc")


def _chk(a, name="array"):
    assert isinstance(a, np.ndarray) and a.dtype == I64, f"{name}: expected int64, got {getattr(a, 'dtype', type(a))}"
    return a


# --------------------------------------------------------------------------
# configuration
# --------------------------------------------------------------------------
def default_cfg(width=64, height=48):
    """Register-level configuration (mirrors regmap.py reset values)."""
    return dict(
        WIDTH=width, HEIGHT=height, RAW_BITS=12, CFA_PHASE=0,
        BL=[0, 0, 0, 0], DPC_T=256, WB_GAIN=[256, 256, 256],
        DEMOSAIC_MODE=0,
        CCM=[1024, 0, 0, 0, 1024, 0, 0, 0, 1024],
        GAMMA=[srgb_gamma_lut()] * 3,
        CSC_MODE=0, AWB_DARK_THR=64, AWB_SAT_THR=4000,
        BYPASS=dict(blc=0, dpc=0, wb=0, demosaic=0, ccm=0, gamma=0, csc=0, lsc=0),
        LSC_CX=0, LSC_CY=0, LSC_K=[0, 0, 0, 0],
        AF_WIN=0, AF_ZONE=0x00008008,
    )


def srgb_oetf(v):
    v = np.asarray(v, dtype=np.float64)
    return np.where(v <= 0.0031308, 12.92 * v, 1.055 * np.power(np.maximum(v, 0), 1 / 2.4) - 0.055)


def srgb_eotf_inv(v):
    """sRGB (non-linear, 0..1) -> linear."""
    v = np.asarray(v, dtype=np.float64)
    return np.where(v <= 0.04045, v / 12.92, np.power((v + 0.055) / 1.055, 2.4))


def srgb_gamma_lut():
    """LUT[i] = round-half-up(255 * oetf(i/4095)) as int64[4096]."""
    i = np.arange(4096, dtype=np.float64)
    return np.floor(255.0 * srgb_oetf(i / 4095.0) + 0.5).astype(I64)


# --------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------
def site_map(h, w, phase):
    """RGGB-relative site index (0 R, 1 Gr, 2 Gb, 3 B) of every pixel."""
    y = np.arange(h, dtype=I64)[:, None]
    x = np.arange(w, dtype=I64)[None, :]
    ry = (y ^ (phase >> 1)) & 1
    rx = (x ^ phase) & 1
    return (ry * 2 + rx).astype(I64)


def colour_map(h, w, phase):
    return SITE_COLOUR[site_map(h, w, phase)]


def pos_map(h, w):
    y = np.arange(h, dtype=I64)[:, None]
    x = np.arange(w, dtype=I64)[None, :]
    return ((y & 1) << 1) | (x & 1)


def reflect101_index(i, n):
    """Scalar reflect-101 index (periodic, works for n >= 2)."""
    assert n >= 2
    p = 2 * (n - 1)
    i = i % p
    return i if i < n else p - i


class Win5:
    """5x5 reflect-101 window accessor: w(dy, dx) -> (H, W) int64 view."""

    def __init__(self, img):
        _chk(img, "window input")
        self.h, self.w = img.shape
        assert self.h >= 2 and self.w >= 2, "frames must be at least 2x2"
        self.p = np.pad(img, 2, mode="reflect")

    def __call__(self, dy, dx):
        return self.p[2 + dy:2 + dy + self.h, 2 + dx:2 + dx + self.w]


# --------------------------------------------------------------------------
# stages
# --------------------------------------------------------------------------
def eff_raw_bits(rb):
    """RAW_BITS as used by the datapath: 10 -> 10, any other value (0..15) -> 12
    (rtl/blc.sv: is10 = RAW_BITS == 10; docs/regmap.md)."""
    return 10 if int(rb) == 10 else 12


def stage_blc(raw, cfg):
    """x' = max(x - BL[pos], 0) << (12 - rb); x = TDATA[rb-1:0], rb = eff_raw_bits(RAW_BITS)."""
    _chk(raw, "blc in")
    rb = eff_raw_bits(cfg["RAW_BITS"])
    x = raw & ((1 << rb) - 1)
    sh = 12 - rb
    if cfg["BYPASS"]["blc"]:
        return _chk((x << sh).astype(I64))
    bl = np.asarray(cfg["BL"], dtype=I64)[pos_map(*raw.shape)]
    return _chk((np.maximum(x - bl, 0) << sh).astype(I64))


SAME_COLOUR_8 = [(-2, -2), (-2, 0), (-2, 2), (0, -2), (0, 2), (2, -2), (2, 0), (2, 2)]
ORTHO_4 = [(-2, 0), (0, -2), (0, 2), (2, 0)]


def stage_dpc(img, cfg, return_fire=False):
    """Defect-pixel correction on the uncorrected 5x5 window."""
    _chk(img, "dpc in")
    if cfg["BYPASS"]["dpc"]:
        out = img.copy()
        return (out, np.zeros(img.shape, bool)) if return_fire else out
    w = Win5(img)
    nb = np.stack([w(dy, dx) for dy, dx in SAME_COLOUR_8])
    mx, mn = nb.max(0), nb.min(0)
    t = int(cfg["DPC_T"])
    fire = (img > mx + t) | (img < mn - t)
    orth = np.sort(np.stack([w(dy, dx) for dy, dx in ORTHO_4]), axis=0)
    corr = (orth[1] + orth[2] + 1) >> 1
    out = np.where(fire, corr, img).astype(I64)
    return (_chk(out), fire) if return_fire else _chk(out)


def stage_awb_stats(img, cfg):
    """Per-colour sums (36 b) and counts (22 b) of pixels with DARK < v < SAT."""
    _chk(img, "stats in")
    col = colour_map(*img.shape, cfg["CFA_PHASE"])
    m = (img > cfg["AWB_DARK_THR"]) & (img < cfg["AWB_SAT_THR"]) & stats_xwin(img.shape, cfg)
    s = [int(img[(col == c) & m].sum()) for c in range(3)]
    n = [int(((col == c) & m).sum()) for c in range(3)]
    assert all(v < (1 << 36) for v in s) and all(v < (1 << 22) for v in n)
    return dict(SUM=s, CNT=n)


def stage_wb(img, cfg):
    _chk(img, "wb in")
    if cfg["BYPASS"]["wb"]:
        return img.copy()
    g = np.asarray(cfg["WB_GAIN"], dtype=I64)[colour_map(*img.shape, cfg["CFA_PHASE"])]
    return _chk(np.minimum(4095, (img * g + 128) >> 8).astype(I64))


def _clamp12(v):
    return np.clip(v, 0, 4095).astype(I64)


def stage_demosaic(img, cfg):
    """Returns (3, H, W) int64 RGB u12."""
    _chk(img, "demosaic in")
    h, w_ = img.shape
    if cfg["BYPASS"]["demosaic"]:
        return np.stack([img, img, img]).astype(I64)
    s = site_map(h, w_, cfg["CFA_PHASE"])
    w = Win5(img)
    c = img
    n1, s1, w1, e1 = w(-1, 0), w(1, 0), w(0, -1), w(0, 1)
    n2, s2, w2, e2 = w(-2, 0), w(2, 0), w(0, -2), w(0, 2)
    d1 = w(-1, -1) + w(-1, 1) + w(1, -1) + w(1, 1)
    if cfg["DEMOSAIC_MODE"] == 0:   # Malvar-He-Cutler, kernels x16
        kg = 8 * c + 4 * (n1 + s1 + w1 + e1) - 2 * (n2 + s2 + w2 + e2)
        kh = 10 * c + 8 * (w1 + e1) - 2 * (w2 + e2) + (n2 + s2) - 2 * d1
        kv = 10 * c + 8 * (n1 + s1) - 2 * (n2 + s2) + (w2 + e2) - 2 * d1
        kd = 12 * c + 4 * d1 - 3 * (n2 + s2 + w2 + e2)
        G = _clamp12((kg + 8) >> 4)
        H = _clamp12((kh + 8) >> 4)
        V = _clamp12((kv + 8) >> 4)
        D = _clamp12((kd + 8) >> 4)
    elif cfg["DEMOSAIC_MODE"] == 1:  # bilinear on the centre 3x3
        G = (n1 + s1 + w1 + e1 + 2) >> 2
        H = (w1 + e1 + 1) >> 1
        V = (n1 + s1 + 1) >> 1
        D = (d1 + 2) >> 2
    else:
        raise ValueError("DEMOSAIC_MODE")
    R = np.select([s == SITE_R, s == SITE_GR, s == SITE_GB, s == SITE_B], [c, H, V, D])
    Gc = np.select([s == SITE_R, s == SITE_GR, s == SITE_GB, s == SITE_B], [G, c, c, G])
    B = np.select([s == SITE_R, s == SITE_GR, s == SITE_GB, s == SITE_B], [D, V, H, c])
    return _chk(np.stack([R, Gc, B]).astype(I64))


def stage_ccm(rgb, cfg):
    _chk(rgb, "ccm in")
    if cfg["BYPASS"]["ccm"]:
        return rgb.copy()
    m = np.asarray(cfg["CCM"], dtype=I64).reshape(3, 3)
    assert np.all((m >= -32768) & (m <= 32767))
    out = np.einsum("ij,jhw->ihw", m, rgb)
    return _chk(_clamp12((out + 512) >> 10))


def stage_gamma(rgb, cfg):
    _chk(rgb, "gamma in")
    if cfg["BYPASS"]["gamma"]:
        return (rgb >> 4).astype(I64)
    return _chk(np.stack([np.asarray(cfg["GAMMA"][i], dtype=I64)[rgb[i]] for i in range(3)]))


def stats_xwin(shape, cfg):
    """Statistics column window: STATS_X0 <= local x + X_OFFSET < STATS_X1 (broadcast to shape)."""
    h, w = shape
    gx = np.arange(w, dtype=I64) + int(cfg.get("X_OFFSET", 0))
    m = (gx >= int(cfg.get("STATS_X0", 0))) & (gx < int(cfg.get("STATS_X1", 4095)))
    return np.broadcast_to(m[None, :], (h, w))


def stage_ae_hist(rgb8, cfg=None):
    """64-bin luma histogram: counts of (BT.601 full-range Y of the gamma output) >> 2,
    over the statistics column window."""
    _chk(rgb8, "ae_hist in")
    y, _, _ = csc_ycrcb(rgb8[0], rgb8[1], rgb8[2])
    if cfg is not None:
        y = y[stats_xwin(y.shape, cfg)]
    h = np.bincount((y >> 2).reshape(-1), minlength=64).astype(np.int64)
    assert h.size == 64 and int(h.max()) < (1 << 23)
    return [int(v) for v in h]


def af_fields(cfg):
    win, zone = int(cfg.get("AF_WIN", 0)), int(cfg.get("AF_ZONE", 0x00008008))
    return dict(x0=win & 0xFFF, y0=(win >> 16) & 0xFFF, zw=zone & 0xFFF, zh=(zone >> 12) & 0xFFF,
                core=(zone >> 24) & 0xFF)


def af_filter(y):
    """[-1 2 -1] horizontal, reflect-101 at the line ends (== cv2.filter2D BORDER_REFLECT_101)."""
    yp = np.pad(y, ((0, 0), (1, 1)), mode="reflect")
    return 2 * y - yp[:, :-2] - yp[:, 2:]


def af_zone_sums(f, y, cfg):
    """8 x 6 zone sums of max(|f| - CORE, 0) and of Y, inside the statistics column window
    (32-bit, modulo 2^32).  Returns (FV[48], YS[48])."""
    a = af_fields(cfg)
    h, w = y.shape
    v = np.maximum(np.abs(f) - a["core"], 0)
    gx = np.arange(w, dtype=I64) + int(cfg.get("X_OFFSET", 0))
    yy = np.arange(h, dtype=I64)
    fv, ys = [0] * 48, [0] * 48
    if a["zw"] == 0 or a["zh"] == 0:
        return fv, ys
    zc = (gx - a["x0"]) // a["zw"]
    zr = (yy - a["y0"]) // a["zh"]
    colok = (gx >= a["x0"]) & (zc < 8) & stats_xwin((1, w), cfg)[0]
    rowok = (yy >= a["y0"]) & (zr < 6)
    for r in range(6):
        rm = rowok & (zr == r)
        if not rm.any():
            continue
        for c in range(8):
            cm = colok & (zc == c)
            if not cm.any():
                continue
            fv[r * 8 + c] = int(v[np.ix_(rm, cm)].sum()) & 0xFFFFFFFF
            ys[r * 8 + c] = int(y[np.ix_(rm, cm)].sum()) & 0xFFFFFFFF
    return fv, ys


def stage_af(rgb8, cfg):
    """AF statistics on the luma of the gamma output (v1.7)."""
    _chk(rgb8, "af in")
    y, _, _ = csc_ycrcb(rgb8[0], rgb8[1], rgb8[2])
    return af_zone_sums(af_filter(y), y, cfg)


def csc_ycrcb(r, g, b):
    """BT.601 full range, == cv2.COLOR_RGB2YCrCb on uint8."""
    y = (4899 * r + 9617 * g + 1868 * b + 8192) >> 14
    cr = np.clip(((r - y) * 11682 + (128 << 14) + 8192) >> 14, 0, 255)
    cb = np.clip(((b - y) * 9241 + (128 << 14) + 8192) >> 14, 0, 255)
    return y, cr, cb


def stage_lsc(img, cfg):
    """Lens-shading correction (stretch goal), radial gain per CFA position p = {y0, x0}:
    r2 = (x-CX)^2 + (y-CY)^2, g = min(4095, 1024 + (K[p]*r2 >> 16)), y = min(4095, (x*g + 512) >> 10).
    K = 0 (default) or bypass -> identity."""
    _chk(img, "lsc in")
    if cfg["BYPASS"].get("lsc", 0):
        return img.copy()
    h, w = img.shape
    k = np.asarray(cfg.get("LSC_K", [0, 0, 0, 0]), dtype=I64)[pos_map(h, w)]
    y = np.arange(h, dtype=I64)[:, None] - int(cfg.get("LSC_CY", 0))
    gx = (np.arange(w, dtype=I64) + int(cfg.get("X_OFFSET", 0))) & 4095   # global column (12 bits)
    x = gx[None, :] - int(cfg.get("LSC_CX", 0))
    g = np.minimum(4095, 1024 + ((k * (x * x + y * y)) >> 16))
    return _chk(np.minimum(4095, (img * g + 512) >> 10).astype(I64))


def csc_mode(cfg):
    """Effective CSC mode: 0 YCbCr 4:4:4, 1 RGB (also when bypassed), 2 YCbCr 4:2:2; 3 behaves as 0."""
    if cfg["BYPASS"]["csc"] or cfg["CSC_MODE"] == 1:
        return 1
    return 2 if cfg["CSC_MODE"] == 2 else 0


def stage_csc(rgb8, cfg):
    """Returns (3,H,W): (Y,Cr,Cb) for CSC_MODE 0 and 2 (4:4:4 before chroma decimation),
    (R,G,B) for mode 1 / bypass."""
    _chk(rgb8, "csc in")
    if csc_mode(cfg) == 1:
        return rgb8.copy()
    return _chk(np.stack(csc_ycrcb(rgb8[0], rgb8[1], rgb8[2])).astype(I64))


def pack_tdata(out3, cfg):
    """24-bit m_axis TDATA, Xilinx UG934 order.
    YCbCr 4:4:4: [7:0]=Y [15:8]=Cb [23:16]=Cr ; RGB: [7:0]=G [15:8]=B [23:16]=R.
    YCbCr 4:2:2 (mode 2): [7:0]=Y, [15:8]=Cb on even x / Cr of the preceding even x on odd x
    (BT.601 co-sited chroma), [23:16]=0."""
    m = csc_mode(cfg)
    if m == 1:
        r, g, b = out3
        return (r << 16) | (b << 8) | g
    y, cr, cb = out3
    if m == 2:
        c = cb.copy()
        c[:, 1::2] = cr[:, 0::2][:, :c[:, 1::2].shape[1]]
        return (c << 8) | y
    return (cr << 16) | (cb << 8) | y


# --------------------------------------------------------------------------
# the chain
# --------------------------------------------------------------------------
def run_chain(raw, cfg):
    """Full frame chain; returns dict of every tap (int64 arrays)."""
    raw = np.asarray(raw, dtype=I64)
    h, w = raw.shape
    assert (w, h) == (cfg["WIDTH"], cfg["HEIGHT"]), "frame size != WIDTH/HEIGHT"
    t = {}
    t["blc"] = stage_blc(raw, cfg)
    t["lsc"] = stage_lsc(t["blc"], cfg)
    t["dpc"], t["dpc_fire"] = stage_dpc(t["lsc"], cfg, return_fire=True)
    t["stats"] = stage_awb_stats(t["dpc"], cfg)
    t["wb"] = stage_wb(t["dpc"], cfg)
    t["demosaic"] = stage_demosaic(t["wb"], cfg)
    t["ccm"] = stage_ccm(t["demosaic"], cfg)
    t["gamma"] = stage_gamma(t["ccm"], cfg)
    t["csc"] = stage_csc(t["gamma"], cfg)
    # AE statistics (stretch "AE"): 64-bin histogram of BT.601 Y >> 2 of the gamma
    # output; published together with the AWB statistics, so it lives in the same dict
    t["stats"]["HIST"] = stage_ae_hist(t["gamma"], cfg)
    t["stats"]["AF_FV"], t["stats"]["AF_YS"] = stage_af(t["gamma"], cfg)
    t["tdata"] = pack_tdata(t["csc"], cfg)
    return t


# --------------------------------------------------------------------------
# stream-level frame_guard model (error injection)
# --------------------------------------------------------------------------
ERR_EARLY_EOL, ERR_LATE_EOL, ERR_MISSING_SOF, ERR_MID_SOF = 0, 1, 2, 3
ST_SOFT_ABORT = 5            # STATUS bit (sticky): a soft reset hit a frame in flight
SOFT_RESET = "SOFT_RESET"    # marker in a guard_stream beat list


def guard_stream(beats, width, height):
    """Model of frame_guard on a list of accepted input beats.

    beats: iterable of (data, sof, eol).
    Returns (frames, status) where frames is a list of dicts
      {raw: (H,W) int64 (aborted frames are zero-filled), n_valid: int, dropped: bool}
    and status = {sticky: 4-bit mask, ERRORS, FRAMES_IN, FRAMES_DROPPED}.

    Semantics (see docs/spec.md, "frame_guard"):
      IDLE  : SOF beat starts a frame.  Non-SOF beat -> missing_sof error, DROP.
      ACTIVE: SOF beat  -> mid_sof error; current frame aborted (zero-filled),
                           the SOF beat starts the next frame.
              EOL at x != W-1 -> early_eol; no EOL at x == W-1 -> late_eol;
                           the offending beat is discarded, frame aborted, DROP.
      DROP  : discard beats until an SOF beat, which starts a frame.
    An aborted frame's output is the raster prefix of n_valid pixels (positions
    before the offending beat); the rest of the frame produces no output and
    its AWB statistics are discarded.

    A beat entry equal to SOFT_RESET models CTRL.soft_reset issued after every
    preceding beat was accepted (spec §3.1): a frame whose input is still open
    (ACTIVE) is aborted -> FRAMES_DROPPED++, sticky soft_abort, record with
    soft=True.  Its emitted output is only *a* raster prefix of the n_valid
    received pixels (pixels still inside the pipeline are flushed, so the exact
    length is timing-dependent) and the last emitted beat may lack TLAST.
    The guard restarts in IDLE (a later non-SOF beat -> missing_sof).  A frame
    whose input is complete but whose output is still draining is also aborted
    by a soft reset in the RTL; that case is timing-only and is modelled by
    the testbench (tb/verilator/run_bitexact.py, Vec.soft_reset).

    Held mid-frame SOF (review round 2, N2): the RTL holds the SOF beat that
    aborted a frame (FILL, then HOLD) and starts the next frame with it only
    once the pipeline is empty.  A SOFT_RESET marker that directly follows such
    a beat models a soft reset issued before that start (during FILL / HOLD):
    the held beat is discarded and nothing more is counted (spec §3.1: the
    aborted frame was already counted; FRAMES_IN is not incremented for the
    held beat).  Callers must issue the soft reset accordingly (the fill of the
    rest of the aborted frame plus the drain take >= W*H - n_valid + 2W cycles).
    """
    W, H = width, height
    frames, sticky, errors, fin, fdrop = [], 0, 0, 0, 0
    state, buf, idx = "IDLE", None, 0
    held = False                 # the open frame was started by a held mid-frame SOF and has no other beat yet

    def start():
        nonlocal buf, idx, fin
        buf = np.zeros(W * H, dtype=I64)
        idx = 0
        fin += 1

    def abort():
        nonlocal fdrop, state
        frames.append(dict(raw=buf.reshape(H, W), n_valid=idx, dropped=True))
        fdrop += 1

    def err(code):
        nonlocal sticky, errors
        sticky |= 1 << code
        errors += 1

    for b in beats:
        if isinstance(b, str):
            assert b == SOFT_RESET, b
            if state == "ACTIVE" and held:
                fin -= 1                 # the held SOF never started a frame: discarded
            elif state == "ACTIVE":
                frames.append(dict(raw=buf.reshape(H, W), n_valid=idx, dropped=True, soft=True))
                fdrop += 1
                sticky |= 1 << ST_SOFT_ABORT
            state = "IDLE"
            held = False
            continue
        data, sof, eol = b
        held = False
        if state in ("IDLE", "DROP"):
            if sof:
                start()
                state = "ACTIVE"
            else:
                if state == "IDLE":
                    err(ERR_MISSING_SOF)
                    state = "DROP"
                continue
        else:  # ACTIVE
            if sof:
                err(ERR_MID_SOF)
                abort()
                start()
                held = True
            else:
                x = idx % W
                if eol and x != W - 1:
                    err(ERR_EARLY_EOL)
                    abort()
                    state = "DROP"
                    continue
                if (not eol) and x == W - 1:
                    err(ERR_LATE_EOL)
                    abort()
                    state = "DROP"
                    continue
        buf[idx] = data
        idx += 1
        if idx == W * H:
            frames.append(dict(raw=buf.reshape(H, W), n_valid=idx, dropped=False))
            state = "IDLE"
    return frames, dict(sticky=sticky, ERRORS=errors, FRAMES_IN=fin, FRAMES_DROPPED=fdrop,
                        FRAMES_OUT=sum(1 for f in frames if not f["dropped"]))


def expected_output_beats(frame, cfg):
    """Output beats (tdata, sof, eol) of one guard frame record."""
    t = run_chain(frame["raw"], cfg)
    td = t["tdata"].reshape(-1)
    W = cfg["WIDTH"]
    n = frame["n_valid"]
    return [(int(td[i]), int(i == 0), int(i % W == W - 1)) for i in range(n)]
