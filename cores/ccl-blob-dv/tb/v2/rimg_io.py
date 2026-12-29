"""Stimulus / result I/O for the rimg_top Verilator harness (tb/v2/harness_rimg.cpp) + exact comparison
against golden/rimg_model.py. Used by scripts/v2_*.py and mutation/run_mutants_v2.py."""
import os
import struct
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from golden import rimg_bfs as G  # noqa: E402
from golden import rimg_model as M  # noqa: E402

REG = dict(VERSION=0x00, CTRL=0x04, H=0x08, Z_TOL=0x0C, Z_MAX=0x10, TAN=0x14, A_LEFT=0x18, B_LEFT=0x1C,
           A_UP=0x20, B_UP=0x24, N_MIN=0x28, FRAME_COUNT=0x2C, LAST_NOBJ=0x30, LAST_NALLOC=0x34,
           LAST_STALL=0x38, STATUS=0x3C, KERB_H=0x40, KERB_DRHO=0x44, KERB_DRHO_MIN=0x48)


def cfg_writes(cfg):
    return [(REG["CTRL"], (cfg.up_ring << 2) | (cfg.dbg_en << 1) | cfg.wrap_en), (REG["H"], cfg.h_sensor & 0xFFFF),
            (REG["Z_TOL"], cfg.z_tol), (REG["Z_MAX"], cfg.z_max_gnd & 0xFFFF), (REG["TAN"], cfg.tan_alpha_q10),
            (REG["A_LEFT"], cfg.a_left), (REG["B_LEFT"], cfg.b_left), (REG["A_UP"], cfg.a_up),
            (REG["B_UP"], cfg.b_up), (REG["N_MIN"], cfg.n_min), (REG["KERB_H"], cfg.kerb_h),
            (REG["KERB_DRHO"], cfg.kerb_drho), (REG["KERB_DRHO_MIN"], cfg.kerb_drho_min),
            (0x7C, 0xDEADBEEF), (0xFF, 0x5A5A5A5A),                  # unmapped (0xFF: unaligned, bit 7)
            (REG["FRAME_COUNT"], 0x12345678)]                       # read-only: must be ignored


def strb(addr, wstrb):
    """Address word of a register write with an explicit WSTRB (harness: bit 31 set, WSTRB in bits 19:16)."""
    return 0x80000000 | ((wstrb & 0xF) << 16) | (addr & 0xFF)


# RW registers: address -> (field, width); docs/spec_v2.md 1.2
RW = {0x04: ("ctrl", 3),0x08: ("h_sensor", 16), 0x0C: ("z_tol", 16), 0x10: ("z_max_gnd", 16),
      0x14: ("tan_alpha_q10", 12), 0x18: ("a_left", 16), 0x1C: ("b_left", 16), 0x20: ("a_up", 16),
      0x24: ("b_up", 16), 0x28: ("n_min", 20), 0x40: ("kerb_h", 16), 0x44: ("kerb_drho", 16),
      0x48: ("kerb_drho_min", 16)}


class RegModel:
    """Independent reference of the rimg_regs register bank (written from docs/spec_v2.md 1.2, not from the RTL):
    per-byte WSTRB, address decoded as addr[7:2], RO / unmapped writes ignored, STATUS W1C (byte 0 strobe, data
    bits 2:0), sticky status bits, LAST_* / FRAME_COUNT from each footer."""

    def __init__(self):
        d = M.Cfg(dbg_en=0)                  # register reset values (CTRL: wrap 1, dbg 0, up_ring 1)
        self.v = {0x04: (d.up_ring << 2) | (d.dbg_en << 1) | d.wrap_en, 0x08: d.h_sensor & 0xFFFF, 0x0C: d.z_tol,
                  0x10: d.z_max_gnd & 0xFFFF, 0x14: d.tan_alpha_q10, 0x18: d.a_left, 0x1C: d.b_left,
                  0x20: d.a_up, 0x24: d.b_up, 0x28: d.n_min, 0x40: d.kerb_h, 0x44: d.kerb_drho, 0x48: d.kerb_drho_min}
        self.frames = self.nobj = self.nalloc = self.stall = 0
        self.status = 0

    def write(self, addr, data):
        st = (addr >> 16) & 0xF if addr & 0x80000000 else 0xF
        a = addr & 0xFC
        if a in RW:
            w = RW[a][1]
            old = self.v[a]
            new = 0
            for i in range(4):
                src = data if (st >> i) & 1 else old
                new |= ((src >> (8 * i)) & 0xFF) << (8 * i)
            self.v[a] = new & ((1 << w) - 1)
        elif a == 0x3C and st & 1:
            self.status &= ~(data & 7)

    def cfg(self):
        sx = lambda v: v - 0x10000 if v & 0x8000 else v  # noqa: E731
        c = self.v[0x04]
        return M.Cfg(wrap_en=c & 1, dbg_en=(c >> 1) & 1, up_ring=(c >> 2) & 1, h_sensor=sx(self.v[0x08]), z_tol=self.v[0x0C],
                     z_max_gnd=sx(self.v[0x10]), tan_alpha_q10=self.v[0x14], a_left=self.v[0x18],
                     b_left=self.v[0x1C], a_up=self.v[0x20], b_up=self.v[0x24], n_min=self.v[0x28],
                     kerb_h=self.v[0x40], kerb_drho=self.v[0x44], kerb_drho_min=self.v[0x48])

    def footer(self, footer_words, framing_err_bits=0):
        self.frames += 1
        self.nobj = footer_words[0] & 0xFFFF
        self.nalloc = footer_words[1] & 0xFFFF
        self.stall = footer_words[7]
        self.status |= (footer_words[5] & 1)
        self.status |= framing_err_bits

    def read(self, addr):
        a = addr & 0xFC if addr < 0x100 else None
        if a == 0x00:
            return M.VERSION
        if a in self.v:
            return self.v[a]
        return {0x2C: self.frames & 0xFFFFFFFF, 0x30: self.nobj, 0x34: self.nalloc, 0x38: self.stall,
                0x3C: self.status}.get(a, 0)


def beats_of(words, rings, cols, flags=None):
    """words (cols, rings) TDATA -> beats with TUSER (col 0 ring 0) and TLAST (ring RINGS-1); flags overrides."""
    w = np.asarray(words, dtype=np.uint32).reshape(cols, rings) & 0xFFFFFF
    if flags is not None:
        return (w | np.asarray(flags, dtype=np.uint32).reshape(cols, rings)).ravel()
    f = np.zeros((cols, rings), np.uint32)
    f[:, rings - 1] |= 1 << 25
    f[0, 0] |= 1 << 24
    return (w | f).ravel()


def write_input(path, frames, rings, cols):
    """frames: list of dict(beats=uint32 array, writes=[(addr, data)], mode=0|1)."""
    with open(path, "wb") as fh:
        fh.write(struct.pack("<5I", 0x474D4952, 1, len(frames), rings, cols))
        for fr in frames:
            wr = fr.get("writes", [])
            fh.write(struct.pack("<2I", fr.get("mode", 1), len(wr)))
            for a, d in wr:
                fh.write(struct.pack("<2I", a, d & 0xFFFFFFFF))
            b = np.asarray(fr["beats"], dtype="<u4")
            assert b.size == rings * cols
            fh.write(b.tobytes())


def run(build, inp, out, seed=1, gap=0.0, bp=0.0, dbp=None, timeout=3600, extra=()):
    cmd = [os.path.join(build, "harness"), "--in", inp, "--out", out, "--seed", str(seed), "--gap", str(gap),
           "--bp", str(bp), "--quiet"] + (["--dbg-bp", str(dbp)] if dbp is not None else []) + list(extra)
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, cwd=ROOT)
        return p.returncode, p.stdout.decode(errors="replace")
    except subprocess.TimeoutExpired:
        return -999, "timeout"


def read_output(path):
    raw = open(path, "rb").read()
    if len(raw) < 8 or struct.unpack("<2I", raw[:8]) != (0x4F4D4952, 1):
        raise ValueError("bad output header")
    a = np.frombuffer(raw[8:8 + (len(raw) - 8) // 12 * 12], dtype="<u4").reshape(-1, 3)
    obj = [(int(d), int(f & 1), int((f >> 1) & 1)) for k, d, f in a if k == 1]
    dbg = [(int(d), int(f & 1)) for k, d, f in a if k == 2]
    regs = {int(f): int(d) for k, d, f in a if k == 3}
    return obj, dbg, regs


def read_output_segments(path):
    """Output of a run with mid-stream resets (harness --rst): -> (segments, regs). The kind-9 markers split the
    streams; segments[0] starts at frame 0, segments[k] at the frame resumed after the k-th reset (marker data).
    Each segment: dict(start, cycle, obj=[(data, last, user)], dbg=[(data, last)])."""
    raw = open(path, "rb").read()
    if len(raw) < 8 or struct.unpack("<2I", raw[:8]) != (0x4F4D4952, 1):
        raise ValueError("bad output header")
    a = np.frombuffer(raw[8:8 + (len(raw) - 8) // 12 * 12], dtype="<u4").reshape(-1, 3)
    segs = [dict(start=0, cycle=0, obj=[], dbg=[])]
    regs = {}
    for k, d, f in a.tolist():
        if k == 9:
            segs.append(dict(start=int(d), cycle=int(f), obj=[], dbg=[]))
        elif k == 1:
            segs[-1]["obj"].append((int(d), int(f & 1), int((f >> 1) & 1)))
        elif k == 2:
            segs[-1]["dbg"].append((int(d), int(f & 1)))
        elif k == 3:
            regs[int(f)] = int(d)
    return segs, regs


def split_obj(obj):
    """-> list of frames, each list of (data, last, user) beats ending with the footer's last beat."""
    frames, cur = [], []
    for b in obj:
        cur.append(b)
        if b[1] and b[2]:
            frames.append(cur)
            cur = []
    return frames, cur


def split_dbg(dbg):
    frames, cur = [], []
    for b in dbg:
        cur.append(b)
        if b[1]:
            frames.append(cur)
            cur = []
    return frames, cur


def compare_frame(fe, res, got_obj, got_dbg, dbg_en=1):
    """Exact compare of one frame against the model. Returns list of mismatch strings (empty = equal)."""
    errs = []
    exp_obj = M.obj_stream(res)
    if got_obj != exp_obj:
        n = min(len(got_obj), len(exp_obj))
        first = next((i for i in range(n) if got_obj[i] != exp_obj[i]), n)
        errs.append(f"obj stream: {len(got_obj)} beats vs {len(exp_obj)} expected, first diff at beat {first}: "
                    f"got {got_obj[first] if first < len(got_obj) else None} exp {exp_obj[first] if first < len(exp_obj) else None}")
    exp_dbg = M.dbg_beats(fe, res, dbg_en)
    if dbg_en and got_dbg != exp_dbg:
        n = min(len(got_dbg), len(exp_dbg))
        first = next((i for i in range(n) if got_dbg[i] != exp_dbg[i]), n)
        errs.append(f"dbg stream: {len(got_dbg)} beats vs {len(exp_dbg)} expected, first diff at beat {first}: "
                    f"got {hex(got_dbg[first][0]) if first < len(got_dbg) else None} "
                    f"exp {hex(exp_dbg[first][0]) if first < len(exp_dbg) else None}")
    return errs


def decode_dbg(got_dbg, rings, cols):
    """Debug beats of one frame -> (cls, ll, lu, lw, labels) arrays (cols, rings) and dump list."""
    n = rings * cols
    pix = np.array([d for d, _ in got_dbg[:n]], dtype=np.int64)
    if pix.size != n or np.any((pix >> 30) != 1):
        raise ValueError("debug stream: pixel section malformed")
    sh = (cols, rings)
    out = dict(cls=((pix >> 28) & 3).reshape(sh), ll=((pix >> 27) & 1).reshape(sh), lu=((pix >> 26) & 1).reshape(sh),
               lw=((pix >> 25) & 1).reshape(sh), labels=(pix & 0xFFFF).reshape(sh))
    dump = []
    for d, last in got_dbg[n:]:
        if (d >> 30) == 2:
            dump.append((((d >> 16) & 0x3FFF), d & 0xFFFF))
        elif (d >> 30) == 3:
            out["n_alloc"] = d & 0xFFFF
    out["dump"] = dump
    return out


def resolve(labels, dump):
    """Provisional labels (2-D array) resolved through the RTL-dumped parent table with the golden's own resolver
    (golden/rimg_bfs.resolve_dump, not the model's)."""
    lab = np.asarray(labels)
    return np.array(G.resolve_dump([int(v) for v in lab.ravel()], dump), dtype=np.int64).reshape(lab.shape)


def decode_obj_frame(beats):
    """-> (records list (decoded tuples), footer words)."""
    recs = []
    body = beats[:-8]
    if len(body) % 8:
        raise ValueError("object stream: partial record")
    for i in range(0, len(body), 8):
        recs.append(G.decode_record([b[0] for b in body[i:i + 8]]))   # independent of the model
    return recs, [b[0] for b in beats[-8:]]


def build(mdir, assert_=1, coverage=0, rings=32, cols=1024, maxl=1024, core_src=None, fe_src=None, log=None):
    cmd = ["make", "-s", "-C", os.path.join(ROOT, "tb", "v2"), "build", f"MDIR={mdir}", f"ASSERT={assert_}",
           f"COVERAGE={coverage}", f"RINGS={rings}", f"COLS={cols}", f"MAXL={maxl}"]
    if core_src:
        cmd.append(f"CORE_SRC={core_src}")
    if fe_src:
        cmd.append(f"FE_SRC={fe_src}")
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=ROOT)
    if log:
        open(log, "w").write(p.stdout.decode(errors="replace"))
    return p.returncode
