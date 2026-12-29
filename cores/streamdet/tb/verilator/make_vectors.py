"""Stimulus + expectation generator for the Verilator full-system harness (tb/verilator/tb_top.cpp).

A test is a list of *phases*. Each phase: CSR size/threshold (written while the core is idle),
an input beat list (pixel, sof, eol) that may contain protocol errors, then an IDLE wait.
Optional phase keys:
  mid   = [(k, [cmd, ...]), ...]  script commands issued once k beats of this phase are accepted
                                  (WAITACC), e.g. refused CSR writes in the middle of a frame
  pre   = [cmd, ...]              commands before the phase's own CSR writes (e.g. refused writes)
  reset = (n_clk, gap, drop_last) end the phase with WAITOUT + RESET n_clk instead of IDLE: the
                                  open frame and the last `drop_last` complete frames are killed
                                  by the reset (their beats are ignored by the harness); frame_id
                                  and all counters restart at 0 afterwards.
  hold  = True                    (with reset) RESET_HOLD instead of RESET: the next phase's beats
                                  are queued *before* the reset, so the source keeps TVALID high
                                  through it (review round 2, N2). The next phase must have
                                  nocfg = True and use the CSR reset values (128x128, THRESH 0):
                                  its first beat is accepted right after the reset, so no CSR write
                                  can precede it.
  nocfg = True                    no CSR size/THRESH writes for this phase (reset values in force)
Expectation = golden.frames_from_stream + golden.run_network + golden.frame_beats per phase
(frame_id continues across phases), i.e. exactly golden.expected_output with a global frame
counter; plus every head cell (mon_head) and the final CSR counters.

With --overlay [--hmax-half N] it also writes exp_vid.bin (uint32 per m_axis_vid beat:
rgb24 | tuser<<24 | tlast<<25) = golden.overlay_frame(frame, golden.peaks(head)) of every frame,
for the overlay harness build (tb/verilator/build.sh <F> ovl, docs/overlay.md).

usage: python3 tb/verilator/make_vectors.py <test> <outdir> [--model model/streamdet_int.npz]
       tests: see TESTS below (python3 tb/verilator/make_vectors.py --list)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))
from streamdet import golden  # noqa: E402

DATA = ROOT / "build" / "data"
LOW_THRESH = -32768          # every local maximum of the score map is a detection
# 16-bit pixel mode (PCB top, docs/pcb.md): set by main() for a 2-input-channel model. Images are then
# uint16 stream words {test, ref} (golden.pack_px16), random pixels / junk use the full 16 bits and
# beats.bin holds uint32 (pixel | sof<<16 | eol<<17).
PX16 = False
PKT = None      # m_axis_det packet version (None: golden.default_pkt of the head)


# ----------------------------------------------------------------------------- beat builders
def img_beats(img):
    H, W = img.shape
    out = []
    for r in range(H):
        for c in range(W):
            out.append((int(img[r, c]), int(r == 0 and c == 0), int(c == W - 1)))
    return out


def junk(rng, n):
    return [(int(rng.integers(0, 65536 if PX16 else 256)), 0, int(rng.integers(0, 2))) for _ in range(n)]


def early_eol(img, r, c):
    b = img_beats(img)
    W = img.shape[1]
    i = r * W + c
    b[i] = (b[i][0], b[i][1], 1)
    return b[: i + 1]           # pixels after the error would be discarded anyway (we append junk)


def missing_eol(img, r):
    b = img_beats(img)
    W = img.shape[1]
    i = r * W + W - 1
    b[i] = (b[i][0], b[i][1], 0)
    return b[: i + 1]


def truncated(img, n):
    return img_beats(img)[:n]


def load_imgs(name):
    if PX16 and name == "hwtest200":  # 128x128 frames of the 16-bit mode: 4 quadrant crops per PCB pair
        a = np.load(DATA / "pcb_hw.npz")["images"]
        a = np.concatenate([a[:, :, y:y + 128, x:x + 128] for y in (0, 128) for x in (0, 128)])
        return golden.pack_px16(a[:, 0], a[:, 1])
    a = np.load(DATA / f"{name}.npz")["images"]
    if a.ndim == 4:                   # PCB pairs (N, 2, H, W) -> packed 16-bit stream pixels
        return golden.pack_px16(a[:, 0], a[:, 1])
    return a


def run_net(img, model):
    return golden.run_network(golden.unpack_px16(img) if img.dtype == np.uint16 else img, model)


def rand_imgs(rng, n, H, W):
    if PX16:                          # independent random reference / test channels
        return golden.pack_px16(_rand_imgs8(rng, n, H, W), _rand_imgs8(rng, n, H, W))
    return _rand_imgs8(rng, n, H, W)


def _rand_imgs8(rng, n, H, W):
    imgs = rng.integers(0, 256, size=(n, H, W)).astype(np.uint8)
    # some structure: dark background with bright blobs (like the scenes) for half of them
    for k in range(0, n, 2):
        imgs[k] //= 8
        for _ in range(3):
            y, x = rng.integers(0, H - 8), rng.integers(0, W - 8)
            imgs[k, y:y + 8, x:x + 8] = rng.integers(128, 256, size=(8, 8))
    return imgs


# ----------------------------------------------------------------------------- tests
def t_real200(model, rng, thresh):
    imgs = load_imgs("hwtest200")
    beats = []
    for im in imgs:
        beats += img_beats(im)
    return [dict(W=128, H=128, thresh=thresh, beats=beats)]


def t_lowthr(model, rng):
    imgs = load_imgs("hwtest200")[:48]
    beats = []
    for im in imgs:
        beats += img_beats(im)
    return [dict(W=128, H=128, thresh=LOW_THRESH, beats=beats)]


def t_stream(model, rng, n=32, thresh=None):
    """nominal streaming: real frames back-to-back (driven 1 px / F clocks by the harness)."""
    imgs = load_imgs("hwtest200")[100:100 + n]
    beats = []
    for im in imgs:
        beats += img_beats(im)
    return [dict(W=128, H=128, thresh=thresh, beats=beats)]


def t_bp(model, rng):
    """back-pressure stress, low threshold (many detection beats): 128x128 real + random frames,
    then 64 16x16 frames (many frames in flight: frame-info FIFO), then 16 random 32x32 frames."""
    ph = []
    imgs = load_imgs("hwtest200")
    beats = []
    for k in rng.choice(len(imgs), 4, replace=False):
        beats += img_beats(imgs[k])
    for im in rand_imgs(rng, 4, 128, 128):
        beats += img_beats(im)
    ph.append(dict(W=128, H=128, thresh=LOW_THRESH, beats=beats))
    s16 = load_imgs("scenes_16x16")
    beats = []
    for k in rng.choice(len(s16), 32, replace=False):
        beats += img_beats(s16[k])
    for im in rand_imgs(rng, 32, 16, 16):
        beats += img_beats(im)
    ph.append(dict(W=16, H=16, thresh=LOW_THRESH, beats=beats))
    beats = []
    for im in rand_imgs(rng, 16, 32, 32):
        beats += img_beats(im)
    ph.append(dict(W=32, H=32, thresh=LOW_THRESH, beats=beats))
    return ph


def t_sizes(model, rng, thresh):
    """size changes between idle phases: 16x16, 128x64 (HxW), 64x128, 48x32, 128x128, 16x16."""
    ph = []
    s16 = load_imgs("scenes_16x16")
    s12864 = load_imgs("scenes_128x64")
    hw = load_imgs("hwtest200")
    ph.append(dict(W=16, H=16, thresh=thresh, beats=sum((img_beats(s16[k]) for k in range(32)), [])))
    ph.append(dict(W=64, H=128, thresh=thresh, beats=sum((img_beats(s12864[k]) for k in range(16)), [])))
    ph.append(dict(W=128, H=64, thresh=thresh, beats=sum((img_beats(hw[k, 32:96, :]) for k in range(8)), [])))
    ph.append(dict(W=32, H=48, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 6, 48, 32)), [])))
    ph.append(dict(W=128, H=128, thresh=thresh, beats=sum((img_beats(hw[k]) for k in (7, 8)), [])))
    ph.append(dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 16, 16, 16)), [])))
    ph.append(dict(W=128, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 6, 16, 128)), [])))
    ph.append(dict(W=16, H=128, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 128, 16)), [])))
    return ph


def err_seq(rng, imgs, W, H):
    """Protocol-error sequence (contract §4.2): every error kind, each followed by a resync."""
    it = iter(imgs)
    b = []
    b += img_beats(next(it))                          # clean
    b += junk(rng, 5)                                 # junk before SOF (1 error)
    b += img_beats(next(it))                          # resync
    b += early_eol(next(it), H // 2, 3)               # early EOL mid-frame
    b += junk(rng, 7)                                 # discarded silently (dropping)
    b += img_beats(next(it))
    b += missing_eol(next(it), 2)                     # missing EOL
    b += junk(rng, 3)
    b += img_beats(next(it))
    b += truncated(next(it), W * (H // 3) + 5)        # mid-frame SOF: next frame's SOF interrupts
    b += img_beats(next(it))
    b += missing_eol(next(it), H - 1)                 # error in the very last pixel
    b += junk(rng, 4)
    b += img_beats(next(it))
    b += early_eol(next(it), 0, 0)                    # SOF with TLAST (error on pixel 0)
    b += img_beats(next(it))
    b += early_eol(next(it), H - 1, W - 2)            # early EOL in the last row
    b += img_beats(next(it))
    b += junk(rng, 9)                                 # junk after a clean frame
    b += truncated(next(it), 1)                       # mid-frame SOF right after pixel (0,0)
    b += truncated(next(it), W * H - 1)               # mid-frame SOF at the last pixel
    b += img_beats(next(it))                          # clean
    return b


def t_errors(model, rng):
    ph = []
    hw = load_imgs("hwtest200")
    ph.append(dict(W=128, H=128, thresh=LOW_THRESH, beats=err_seq(rng, list(hw[20:40]), 128, 128)))
    ph.append(dict(W=32, H=32, thresh=LOW_THRESH, beats=err_seq(rng, list(rand_imgs(rng, 20, 32, 32)), 32, 32)))
    ph.append(dict(W=16, H=16, thresh=LOW_THRESH, beats=err_seq(rng, list(load_imgs("scenes_16x16")[:20]), 16, 16)))
    return ph


# ----------------------------------------------------------------------------- review round 1 scenarios
def t_oddw(model, rng):
    """widths that are not powers of two (random images, every local maximum detected)."""
    ph = []
    for (W, H, n) in [(24, 24, 6), (40, 16, 6), (56, 40, 3), (120, 32, 2), (72, 24, 3), (104, 16, 3),
                      (88, 16, 3), (16, 40, 6), (24, 136, 1)]:
        ph.append(dict(W=W, H=H, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, n, H, W)), [])))
    return ph


def t_oddw_real(model, rng, thresh):
    """real scenes cropped to widths 24/40/88/120, trained THRESH (periodic input: zero-stall gate)."""
    hw = load_imgs("hwtest200")
    ph = []
    for (W, H, n) in [(24, 128, 2), (40, 128, 2), (120, 128, 2), (88, 64, 2), (24, 24, 8), (40, 40, 4), (120, 16, 4)]:
        ph.append(dict(W=W, H=H, thresh=thresh, beats=sum((img_beats(hw[k, :H, :W]) for k in range(n)), [])))
    return ph


def t_tall(model, rng):
    """tall frames up to the contract maximum H = 512 (grid row 63 = largest 6-bit cell_y)."""
    ph = []
    for (W, H, n) in [(16, 512, 1), (24, 504, 1), (128, 512, 1), (40, 264, 1)]:
        ph.append(dict(W=W, H=H, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, n, H, W)), [])))
    return ph


def fuzz_beats(rng, W, H, nframes):
    """random mix of clean frames and every protocol-error kind (consecutive errors, junk runs,
    SOF+EOL on pixel 0 repeated, chains of mid-frame SOFs, stray TLAST beats)."""
    b = []
    pmax, pdt = (65536, np.uint16) if PX16 else (256, np.uint8)
    for _ in range(nframes):
        im = rng.integers(0, pmax, size=(H, W)).astype(pdt)
        clean = img_beats(im)
        k = int(rng.integers(0, 10))
        if k <= 2:
            b += clean
        elif k == 3:      # early EOL at a random position
            r, c = divmod(int(rng.integers(0, W * H)), W)
            b += early_eol(im, r, min(c, W - 2))
        elif k == 4:      # missing EOL in a random row
            b += missing_eol(im, int(rng.integers(0, H)))
        elif k == 5:      # mid-frame SOF: truncated frame, the next beat is an SOF
            b += clean[: int(rng.integers(1, W * H))]
        elif k == 6:      # SOF+EOL on pixel 0, repeated
            b += [(int(rng.integers(0, pmax)), 1, 1) for _ in range(int(rng.integers(1, 4)))]
        elif k == 7:      # junk run with random TLAST
            b += junk(rng, int(rng.integers(1, 6)))
        elif k == 8:      # SOF every few pixels (chain of mid-frame SOFs)
            for _ in range(int(rng.integers(2, 5))):
                b += clean[: int(rng.integers(1, 2 * W))]
        else:             # stray TLAST beats, then a clean frame
            b += [(5, 0, 1), (6, 0, 0)] + clean
    b += img_beats(rng.integers(0, pmax, size=(H, W)).astype(pdt))   # end with a clean frame
    return b


def t_fuzz(model, rng):
    """randomised protocol-error injection (seeded); starts with junk + an error right after reset."""
    first = [(1, 0, 0), (2, 0, 1), (3, 1, 1)]
    return [dict(W=16, H=16, thresh=LOW_THRESH, beats=first + fuzz_beats(rng, 16, 16, 60)),
            dict(W=24, H=16, thresh=LOW_THRESH, beats=fuzz_beats(rng, 24, 16, 30)),
            dict(W=32, H=24, thresh=LOW_THRESH, beats=fuzz_beats(rng, 32, 24, 20)),
            dict(W=40, H=16, thresh=LOW_THRESH, beats=fuzz_beats(rng, 40, 16, 12))]


def t_wrap(model, rng):
    """1030 back-to-back 16x16 frames: frame_id wraps 1023 -> 0; early-EOL errors at 1021/1023/1024."""
    b = []
    for k, im in enumerate(rand_imgs(rng, 1030, 16, 16)):
        b += early_eol(im, 3, 5) if k in (1021, 1023, 1024) else img_beats(im)
    return [dict(W=16, H=16, thresh=LOW_THRESH, beats=b)]


def t_reset(model, rng):
    """reset while a partial frame is deep in the pipeline, and reset after the last pixel of a
    frame was accepted but before its footer; frame_id / counters restart, core keeps working."""
    imgs = rand_imgs(rng, 8, 32, 32)
    b1 = img_beats(imgs[0]) + img_beats(imgs[1]) + img_beats(imgs[2])[:900]
    b2 = img_beats(imgs[3]) + img_beats(imgs[4]) + img_beats(imgs[5])
    b3 = img_beats(imgs[6]) + junk(rng, 3) + img_beats(imgs[7])
    return [dict(W=32, H=32, thresh=LOW_THRESH, beats=b1, reset=(7, 7, 0)),
            dict(W=32, H=32, thresh=LOW_THRESH, beats=b2, reset=(1, 5, 1)),
            dict(W=32, H=32, thresh=LOW_THRESH, beats=b3)]


def t_csr(model, rng):
    """CSR size protection at system level (contract §6): IMG_W/IMG_H writes in the middle of a
    frame, while the last frame drains, and with out-of-range values (incl. H > 512) are refused
    with SLVERR and do not disturb the stream; read-back = size in use; afterwards a legal size
    change works and everything stays bit-exact."""
    W, H = 32, 32
    imgs = rand_imgs(rng, 6, H, W)
    beats = sum((img_beats(im) for im in imgs), [])
    n = len(beats)
    refuse_mid = ["CSR_WE 0x08 16", "CSR_WE 0x0C 16", "CSR_WE 0x08 32", "CHECK 0x08 32", "CHECK 0x0C 32",
                  "CHECK 0x14 2"]   # STATUS: busy=1, ERR=0
    mid = [(W * H + 5 * W + 7, refuse_mid),                         # frame 1, row 5
           (3 * W * H - 1, ["CSR_WE 0x08 64", "CHECK 0x08 32"]),    # last pixel of frame 2 in flight
           (n, ["CSR_WE 0x08 16", "CSR_WE 0x0C 64", "CHECK 0x08 32", "CHECK 0x0C 32"])]  # draining
    idle_refused = ["CSR_WE 0x08 136", "CSR_WE 0x08 20", "CSR_WE 0x08 8", "CSR_WE 0x08 0",
                    "CSR_WE 0x0C 520", "CSR_WE 0x0C 1016", "CSR_WE 0x0C 12", "CSR_WE 0x0C 100",
                    "CHECK 0x08 32", "CHECK 0x0C 32"]
    # THRESH follows the same busy rule (review round 2, N4): refused mid-frame and while draining
    mid[0][1].extend(["CSR_WE 0x10 0", "CHECK 0x10 32768"])
    s16 = load_imgs("scenes_16x16")
    # drain window (review round 2, N1): IMG_W / THRESH writes k clocks after the last beat of a
    # phase was accepted. For k >= ~2 the input stage is already idle (in_busy = 0) and only the
    # FRAME_CNT != FOOTER_CNT term of busy refuses the write while L1..L5 / peak / formatter still
    # hold the frame. (The AXI-Lite write itself takes 2 more clocks: AW/W, then the register write.)
    drain = []
    for k in (1, 10, 40, 200):
        b = sum((img_beats(im) for im in rand_imgs(rng, 2, H, W)), [])
        drain.append(dict(W=W, H=H, thresh=LOW_THRESH, beats=b,
                          mid=[(len(b), [f"WAIT {k}", "CSR_WE 0x08 16", "CSR_WE 0x10 0",
                                         "CHECK 0x08 32", "CHECK 0x10 32768", "CHECK 0x14 2"])]))
    return [dict(W=W, H=H, thresh=LOW_THRESH, beats=beats, mid=mid), *drain,
            dict(W=W, H=H, thresh=LOW_THRESH, pre=idle_refused, beats=sum((img_beats(im) for im in rand_imgs(rng, 2, H, W)), [])),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(s16[k]) for k in range(8)), []),
                 mid=[(100, ["CSR_WE 0x0C 512", "CHECK 0x0C 16"])]),
            dict(W=24, H=512, thresh=LOW_THRESH, beats=img_beats(rand_imgs(rng, 1, 512, 24)[0]))]


def t_csrrace(model, rng):
    """Start-of-frame race (review round 2, N1), run with --in periodic so the clock offsets are
    deterministic: after BEATS the first (SOF) beat is accepted at the first clock, decoded at the
    second; size / THRESH writes whose register write lands d = 2..8 clocks after BEATS must be
    refused (busy = beat in the input slice at d = 2, frame open from then on, FRAME_CNT !=
    FOOTER_CNT two clocks later), and the frame must keep its old size. Kills mutants that drop any
    single term of busy (input-slice term, frame-open term, counter term)."""
    W, H = 32, 32
    ph = [dict(W=W, H=H, thresh=LOW_THRESH, beats=img_beats(rand_imgs(rng, 1, H, W)[0]))]
    for d in range(0, 7):
        cmds = ([f"WAIT {d}"] if d else []) + ["CSR_WE 0x0C 16", "CSR_WE 0x10 0", "CHECK 0x0C 32",
                                                "CHECK 0x10 32768"]
        ph.append(dict(W=W, H=H, thresh=LOW_THRESH, beats=img_beats(rand_imgs(rng, 1, H, W)[0]), mid=[(0, cmds)]))
    return ph


def t_rsthold(model, rng):
    """Reset with TVALID held high (review round 2, N2): the source is not reset and keeps offering
    the first beat of the next frame (and an AXI-Lite write + read) through an 8-clock reset that
    hits a partial frame. No beat may be handshaken during reset; after it the stream restarts at
    frame_id 0 and is bit-exact (the next frames run at the CSR reset values 128x128 / THRESH 0)."""
    a = rand_imgs(rng, 2, 32, 32)
    b1 = img_beats(a[0]) + img_beats(a[1])[:600]
    b2 = sum((img_beats(im) for im in load_imgs("hwtest200")[60:62]), [])
    b3 = sum((img_beats(im) for im in rand_imgs(rng, 2, 32, 32)), [])
    return [dict(W=32, H=32, thresh=LOW_THRESH, beats=b1, reset=(8, 3, 0), hold=True),
            dict(W=128, H=128, thresh=0, beats=b2, nocfg=True),
            dict(W=32, H=32, thresh=LOW_THRESH, beats=b3)]


def t_lat(model, rng, W, H=256, n=3):
    """latency measurement at small widths (periodic input, every local maximum detected)."""
    return [dict(W=W, H=H, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, n, H, W)), []))]


def t_threq(model, rng):
    """THRESH boundary: THRESH is set to the score of real local maxima of these frames, so the
    strict compare `score > THRESH` must drop exactly those cells (catches > vs >=)."""
    hw = load_imgs("hwtest200")[40:48]
    scores = sorted(d["score"] for im in hw for d in golden.peaks(run_net(im, model), LOW_THRESH))
    beats = sum((img_beats(im) for im in hw), [])
    return [dict(W=128, H=128, thresh=int(scores[int(q * (len(scores) - 1))]), beats=beats) for q in (0.5, 0.8, 0.95)]


TESTS = {
    "real200": lambda m, r, th: t_real200(m, r, th),
    "lowthr": lambda m, r, th: t_lowthr(m, r),
    "stream": lambda m, r, th: t_stream(m, r, 32, th),
    "bp": lambda m, r, th: t_bp(m, r),
    "sizes": lambda m, r, th: t_sizes(m, r, th),
    "errors": lambda m, r, th: t_errors(m, r),
    "oddw": lambda m, r, th: t_oddw(m, r),
    "oddw_real": lambda m, r, th: t_oddw_real(m, r, th),
    "tall": lambda m, r, th: t_tall(m, r),
    "fuzz": lambda m, r, th: t_fuzz(m, r),
    "wrap": lambda m, r, th: t_wrap(m, r),
    "reset": lambda m, r, th: t_reset(m, r),
    "csr": lambda m, r, th: t_csr(m, r),
    "csrrace": lambda m, r, th: t_csrrace(m, r),
    "rsthold": lambda m, r, th: t_rsthold(m, r),
    "lat16": lambda m, r, th: t_lat(m, r, 16),
    "lat24": lambda m, r, th: t_lat(m, r, 24),
    "threq": lambda m, r, th: t_threq(m, r),
}


# ----------------------------------------------------------------------------- stretch 5: 320x240 (MAX_W = 320)
# docs/shapes.md. For the top generated with --max-w 320 (rtl/generated/F4_320) and the shapes model;
# stimulus = held-out 320x240 shape scenes (build/data/shapes_hw.npz, python -m streamdet.shapes).
def t_s320_real(model, rng, thresh, lo=0, n=24):
    imgs = load_imgs("shapes_hw")[lo:lo + n]
    return [dict(W=320, H=240, thresh=thresh, beats=sum((img_beats(im) for im in imgs), []))]


def t_s320_lowthr(model, rng):
    imgs = load_imgs("shapes_hw")[40:48]
    return [dict(W=320, H=240, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in imgs), []))]


def t_s320_bp(model, rng):
    """back-pressure stress at full width, low threshold (many beats): 3 shape scenes + 2 random
    320x240 frames, 24 small 16x16 frames (many frames in flight), 4 random 320x16 frames."""
    sh = load_imgs("shapes_hw")
    b = sum((img_beats(sh[k]) for k in rng.choice(len(sh), 3, replace=False)), [])
    b += sum((img_beats(im) for im in rand_imgs(rng, 2, 240, 320)), [])
    return [dict(W=320, H=240, thresh=LOW_THRESH, beats=b),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 24, 16, 16)), [])),
            dict(W=320, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 16, 320)), []))]


def t_s320_sizes(model, rng, thresh):
    """size changes between idle phases up to MAX_W = 320: widths that are not powers of two
    (312, 200, 40), the maximum frame 320x512 (grid 40x64: largest cell_x and cell_y), portrait
    240x320, and the 128x128 MNIST frames of the original design."""
    sh = load_imgs("shapes_hw")
    hw = load_imgs("hwtest200")
    return [dict(W=320, H=240, thresh=thresh, beats=sum((img_beats(sh[k]) for k in (0, 1)), [])),
            dict(W=320, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 16, 320)), [])),
            dict(W=16, H=240, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 2, 240, 16)), [])),
            dict(W=312, H=232, thresh=thresh, beats=sum((img_beats(sh[k, :232, :312]) for k in (2, 3)), [])),
            dict(W=200, H=120, thresh=thresh, beats=sum((img_beats(sh[k, 60:180, 60:260]) for k in (4, 5, 6)), [])),
            dict(W=128, H=128, thresh=thresh, beats=sum((img_beats(hw[k]) for k in (7, 8)), [])),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 8, 16, 16)), [])),
            dict(W=320, H=512, thresh=LOW_THRESH, beats=img_beats(rand_imgs(rng, 1, 512, 320)[0])),
            dict(W=240, H=320, thresh=LOW_THRESH, beats=img_beats(rand_imgs(rng, 1, 320, 240)[0])),
            dict(W=40, H=24, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 24, 40)), [])),
            dict(W=320, H=240, thresh=thresh, beats=img_beats(sh[9]))]


def t_s320_errors(model, rng):
    sh = load_imgs("shapes_hw")
    return [dict(W=320, H=240, thresh=LOW_THRESH, beats=err_seq(rng, list(sh[10:30]), 320, 240)),
            dict(W=312, H=24, thresh=LOW_THRESH, beats=err_seq(rng, list(rand_imgs(rng, 20, 24, 312)), 312, 24))]


def t_s320_csr(model, rng):
    """CSR size protection with MAX_W = 320: widths above 320 (328, 336, 512, 2040) and illegal
    values are refused (SLVERR), 320 is accepted; mid-frame / draining writes are refused."""
    W, H = 320, 32
    imgs = rand_imgs(rng, 3, H, W)
    beats = sum((img_beats(im) for im in imgs), [])
    mid = [(W * H + 5 * W + 7, ["CSR_WE 0x08 16", "CSR_WE 0x0C 16", "CSR_WE 0x08 320", "CSR_WE 0x10 0",
                                "CHECK 0x08 320", "CHECK 0x0C 32", "CHECK 0x10 32768", "CHECK 0x14 2"]),
           (len(beats), ["CSR_WE 0x08 16", "CHECK 0x08 320"])]
    idle_refused = ["CSR_WE 0x08 328", "CSR_WE 0x08 336", "CSR_WE 0x08 512", "CSR_WE 0x08 2040",
                    "CSR_WE 0x08 324", "CSR_WE 0x08 8", "CSR_WE 0x0C 520", "CSR_WE 0x0C 100",
                    "CHECK 0x08 320", "CHECK 0x0C 32"]
    return [dict(W=W, H=H, thresh=LOW_THRESH, beats=beats, mid=mid),
            dict(W=W, H=H, thresh=LOW_THRESH, pre=idle_refused,
                 beats=sum((img_beats(im) for im in rand_imgs(rng, 2, H, W)), [])),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 16, 16)), []))]


def t_s320_fuzz(model, rng):
    return [dict(W=320, H=16, thresh=LOW_THRESH, beats=fuzz_beats(rng, 320, 16, 14)),
            dict(W=304, H=24, thresh=LOW_THRESH, beats=fuzz_beats(rng, 304, 24, 8))]


TESTS.update({
    "s320_real": lambda m, r, th: t_s320_real(m, r, th),
    "s320_lowthr": lambda m, r, th: t_s320_lowthr(m, r),
    "s320_stream": lambda m, r, th: t_s320_real(m, r, th, lo=24, n=16),
    "s320_bp": lambda m, r, th: t_s320_bp(m, r),
    "s320_sizes": lambda m, r, th: t_s320_sizes(m, r, th),
    "s320_errors": lambda m, r, th: t_s320_errors(m, r),
    "s320_csr": lambda m, r, th: t_s320_csr(m, r),
    "s320_fuzz": lambda m, r, th: t_s320_fuzz(m, r),
})


# ----------------------------------------------------------------------------- stretch 6: PCB (2 channels, MAX_W = 256)
# docs/pcb.md. For the top generated with --pcb --max-w 256 (rtl/generated/F4_pcb) and the PCB model; stimulus =
# held-out 256x256 reference/test pairs (build/data/pcb_hw.npz, python -m streamdet.pcb), packed into 16-bit
# stream pixels. The width-independent tests (reset, rsthold, csrrace, threq) run unchanged in 16-bit mode
# (their random frames get random 16-bit pixels; the 128x128 frames of threq/rsthold are PCB crops, pcb128).
def t_pcb_real(model, rng, thresh, lo=0, n=24):
    imgs = load_imgs("pcb_hw")[lo:lo + n]
    return [dict(W=256, H=256, thresh=thresh, beats=sum((img_beats(im) for im in imgs), []))]


def t_pcb_lowthr(model, rng):
    imgs = load_imgs("pcb_hw")[40:48]
    return [dict(W=256, H=256, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in imgs), []))]


def t_pcb_bp(model, rng):
    """back-pressure stress at full width, low threshold: 3 PCB pairs + 2 random 256x256 frames,
    24 random 16x16 frames (many frames in flight), 4 random 256x16 frames."""
    sh = load_imgs("pcb_hw")
    b = sum((img_beats(sh[k]) for k in rng.choice(len(sh), 3, replace=False)), [])
    b += sum((img_beats(im) for im in rand_imgs(rng, 2, 256, 256)), [])
    return [dict(W=256, H=256, thresh=LOW_THRESH, beats=b),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 24, 16, 16)), [])),
            dict(W=256, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 16, 256)), []))]


def t_pcb_sizes(model, rng, thresh):
    """size changes between idle phases up to MAX_W = 256: non-power-of-two widths (248, 200, 40), the
    maximum frame 256x512 (grid 32x64: largest cell_y), portrait 120x256, 128x128 crops."""
    sh = load_imgs("pcb_hw")
    return [dict(W=256, H=256, thresh=thresh, beats=sum((img_beats(sh[k]) for k in (0, 1)), [])),
            dict(W=256, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 16, 256)), [])),
            dict(W=16, H=256, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 2, 256, 16)), [])),
            dict(W=248, H=232, thresh=thresh, beats=sum((img_beats(sh[k, :232, :248]) for k in (2, 3)), [])),
            dict(W=200, H=120, thresh=thresh, beats=sum((img_beats(sh[k, 60:180, 30:230]) for k in (4, 5, 6)), [])),
            dict(W=128, H=128, thresh=thresh, beats=sum((img_beats(sh[k, 64:192, 64:192]) for k in (7, 8)), [])),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 8, 16, 16)), [])),
            dict(W=256, H=512, thresh=LOW_THRESH, beats=img_beats(rand_imgs(rng, 1, 512, 256)[0])),
            dict(W=120, H=256, thresh=thresh, beats=img_beats(sh[9, :, 40:160])),
            dict(W=40, H=24, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 24, 40)), [])),
            dict(W=256, H=256, thresh=thresh, beats=img_beats(sh[10]))]


def t_pcb_errors(model, rng):
    sh = load_imgs("pcb_hw")
    return [dict(W=256, H=256, thresh=LOW_THRESH, beats=err_seq(rng, list(sh[11:31]), 256, 256)),
            dict(W=248, H=24, thresh=LOW_THRESH, beats=err_seq(rng, list(rand_imgs(rng, 20, 24, 248)), 248, 24))]


def t_pcb_csr(model, rng):
    """CSR size protection with MAX_W = 256: widths above 256 (264, 272, 320, 512, 2040) and illegal
    values are refused (SLVERR), 256 is accepted; mid-frame / draining writes are refused."""
    W, H = 256, 32
    imgs = rand_imgs(rng, 3, H, W)
    beats = sum((img_beats(im) for im in imgs), [])
    mid = [(W * H + 5 * W + 7, ["CSR_WE 0x08 16", "CSR_WE 0x0C 16", "CSR_WE 0x08 256", "CSR_WE 0x10 0",
                                "CHECK 0x08 256", "CHECK 0x0C 32", "CHECK 0x10 32768", "CHECK 0x14 2"]),
           (len(beats), ["CSR_WE 0x08 16", "CHECK 0x08 256"])]
    idle_refused = ["CSR_WE 0x08 264", "CSR_WE 0x08 272", "CSR_WE 0x08 320", "CSR_WE 0x08 512",
                    "CSR_WE 0x08 2040", "CSR_WE 0x08 252", "CSR_WE 0x08 8", "CSR_WE 0x0C 520", "CSR_WE 0x0C 100",
                    "CHECK 0x08 256", "CHECK 0x0C 32"]
    return [dict(W=W, H=H, thresh=LOW_THRESH, beats=beats, mid=mid),
            dict(W=W, H=H, thresh=LOW_THRESH, pre=idle_refused,
                 beats=sum((img_beats(im) for im in rand_imgs(rng, 2, H, W)), [])),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=sum((img_beats(im) for im in rand_imgs(rng, 4, 16, 16)), []))]


def t_pcb_fuzz(model, rng):
    return [dict(W=256, H=16, thresh=LOW_THRESH, beats=fuzz_beats(rng, 256, 16, 14)),
            dict(W=232, H=24, thresh=LOW_THRESH, beats=fuzz_beats(rng, 232, 24, 8)),
            dict(W=16, H=16, thresh=LOW_THRESH, beats=fuzz_beats(rng, 16, 16, 40))]


TESTS.update({
    "pcb_real": lambda m, r, th: t_pcb_real(m, r, th),
    "pcb_lowthr": lambda m, r, th: t_pcb_lowthr(m, r),
    "pcb_stream": lambda m, r, th: t_pcb_real(m, r, th, lo=24, n=16),
    "pcb_bp": lambda m, r, th: t_pcb_bp(m, r),
    "pcb_sizes": lambda m, r, th: t_pcb_sizes(m, r, th),
    "pcb_errors": lambda m, r, th: t_pcb_errors(m, r),
    "pcb_csr": lambda m, r, th: t_pcb_csr(m, r),
    "pcb_fuzz": lambda m, r, th: t_pcb_fuzz(m, r),
})


# ----------------------------------------------------------------------------- writer
def vid_words(img, dets, hmax_half):
    """expected m_axis_vid beats of one frame (uint32: rgb24 | tuser<<24 | tlast<<25)."""
    H, W = img.shape
    t = golden.overlay_tdata(golden.overlay_frame(img, dets, hmax_half)).astype(np.uint32)
    t[0, 0] |= 1 << 24
    t[:, W - 1] |= 1 << 25
    return t.reshape(-1)


def write(outdir: Path, phases, model, gap=50, drain=50000, overlay_hmax=None):
    outdir.mkdir(parents=True, exist_ok=True)
    all_beats, exp, heads, script = [], [], [], []
    vid = []
    fid = n_err = n_drop = n_det = tot_err = 0
    frames_meta = []
    preloaded = False
    for i, p in enumerate(phases):
        W, H, th = p["W"], p["H"], int(p["thresh"])
        script += list(p.get("pre", []))
        if p.get("nocfg"):
            assert (W, H, th) == (128, 128, 0), "nocfg phases run at the CSR reset values"
        else:
            script += [f"CSR_W 0x08 {W}", f"CSR_W 0x0C {H}", f"CSR_W 0x10 {th & 0xFFFF}"]
        frames, e = golden.frames_from_stream(p["beats"], W, H, 16 if PX16 else 8)
        rst = p.get("reset")
        if rst:
            frames = frames[:len(frames) - rst[2]]
        n_err += e
        tot_err += e
        for img, dropped in frames:
            head = run_net(img, model)
            fb = golden.frame_beats(fid, head, th, dropped, PKT)
            if overlay_hmax is not None:
                assert not rst, "reset phases are not supported with --overlay"
                vid.append(vid_words(img, golden.peaks(head, th, PKT), overlay_hmax))
            exp += fb
            n_det += len(fb) - 1
            n_drop += int(dropped)
            heads.append(np.transpose(head, (1, 2, 0)).reshape(-1, head.shape[0]))
            frames_meta.append(dict(fid=fid, W=W, H=H, dropped=bool(dropped), dets=len(fb) - 1))
            fid += 1
        base = len(all_beats)
        all_beats += p["beats"]
        if not preloaded:
            script.append(f"BEATS {len(p['beats'])}")
        preloaded = False
        for k, cmds in p.get("mid", []):
            script.append(f"WAITACC {base + k}")
            script += list(cmds)
        n_head = sum(len(h) for h in heads)
        if rst:
            assert e == 0, "reset phases must not contain protocol errors"
            if p.get("hold"):
                nxt = phases[i + 1]
                assert nxt.get("nocfg"), "the phase after a RESET_HOLD cannot be configured over CSR"
                script += [f"WAITOUT {len(exp)} {n_head} {rst[1]}", f"BEATS {len(nxt['beats'])}",
                           f"RESET_HOLD {rst[0]}"]
                preloaded = True
            else:
                script += [f"WAITOUT {len(exp)} {n_head} {rst[1]}", f"RESET {rst[0]}"]
            fid = n_err = n_drop = n_det = 0       # everything restarts after reset
        else:
            script.append(f"IDLE {len(exp)} {n_head} {gap}")
    # final counters (contract §6)
    script += [f"CHECK 0x18 {fid}", f"CHECK 0x1C {n_det}", f"CHECK 0x20 {n_err}", f"CHECK 0x24 {n_drop}",
               f"CHECK 0x34 {fid}", f"CHECK 0x14 {1 if n_err else 0}",
               "CSR_W 0x14 1", "CHECK 0x14 0", f"END {drain}"]
    if PX16:
        bb = np.array([p | (s << 16) | (e << 17) for p, s, e in all_beats], np.uint32)
    else:
        bb = np.array([p | (s << 8) | (e << 9) for p, s, e in all_beats], np.uint16)
    bb.tofile(outdir / "beats.bin")
    eo = np.array([v for d, l in exp for v in (d, l)], np.uint64)
    eo.tofile(outdir / "exp_out.bin")
    nch = golden.layers_of(model)[-1][2]
    eh = (np.concatenate(heads) if heads else np.zeros((0, nch))).astype(np.int16)
    eh.tofile(outdir / "exp_head.bin")
    (outdir / "script.txt").write_text("\n".join(script) + "\n")
    if overlay_hmax is not None:
        (np.concatenate(vid) if vid else np.zeros(0, np.uint32)).astype(np.uint32).tofile(outdir / "exp_vid.bin")
    meta = dict(phases=[dict(W=p["W"], H=p["H"], thresh=int(p["thresh"]), beats=len(p["beats"]),
                             reset=bool(p.get("reset")), hold=bool(p.get("hold")), mid_cmds=sum(len(c) for _, c in p.get("mid", [])))
                        for p in phases],
                frames=len(frames_meta), det_beats=sum(f["dets"] for f in frames_meta), footers=len(frames_meta),
                err=tot_err, drop=sum(f["dropped"] for f in frames_meta),
                out_beats=len(exp), head_cells=int(len(eh)), in_beats=len(all_beats), frames_meta=frames_meta)
    (outdir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("test", nargs="?")
    ap.add_argument("outdir", nargs="?")
    ap.add_argument("--model", default=str(ROOT / "model" / "streamdet_int.npz"))
    ap.add_argument("--random-model", type=int, help="use golden.random_model(seed) instead")
    ap.add_argument("--arch", choices=["default", "nano", "pcb"], default="default",
                    help="with --random-model: architecture (nano = golden.NANO_LAYERS, docs/nano.md)")
    ap.add_argument("--thresh", type=int, help="default: model/streamdet_int.json thresh")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--overlay", action="store_true", help="also write exp_vid.bin (m_axis_vid expectation)")
    ap.add_argument("--hmax-half", type=int, default=golden.HMAX_HALF)
    ap.add_argument("--pkt", type=int, choices=[1, 2], default=None,
                    help="m_axis_det packet version of the top under test (its params.json 'pkt'); default: "
                         "2 for a 14-channel head, 1 for a 12-channel head (golden.default_pkt)")
    a = ap.parse_args(argv)
    if a.list:
        print(" ".join(TESTS)); return
    if a.random_model is not None:
        model = golden.random_model(a.random_model,
                                    layers=dict(nano=golden.NANO_LAYERS, pcb=golden.PCB_LAYERS).get(a.arch))
        th = a.thresh if a.thresh is not None else 0
    else:
        model = golden.load_model(a.model)
        js = Path(a.model).with_suffix(".json")
        th = a.thresh if a.thresh is not None else json.loads(js.read_text())["thresh"]
    global PX16, PKT
    PX16 = int(np.asarray(model["w1"]).shape[1]) == 2      # PCB model: 16-bit stream pixels
    PKT = a.pkt
    rng = np.random.default_rng(a.seed)
    phases = TESTS[a.test](model, rng, th)
    meta = write(Path(a.outdir), phases, model, overlay_hmax=a.hmax_half if a.overlay else None)
    print(f"{a.test}: {meta['in_beats']} input beats, {meta['frames']} frames, {meta['out_beats']} m_axis beats "
          f"({meta['det_beats']} det), {meta['head_cells']} head cells, err={meta['err']} drop={meta['drop']}")


if __name__ == "__main__":
    main()
