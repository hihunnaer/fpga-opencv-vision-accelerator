#!/usr/bin/env python3
"""G1 (simulation part): CSI-2 CRC-16 and header ECC unit tests on the RTL (Verilator).

  * rtl/csi2_crc.sv, NB = 1, 2, 4 bytes per clock: 100,000 random packets each,
    length 1..4096 (including lengths that are not multiples of NB), == bit-serial
    model; the two CSI-2 specification examples; the C++ serial model itself is
    re-checked against golden/csi2.py crc16_bitwise on the first 2,000 packets.
  * rtl/csi2_ecc.sv: 100,000 random headers x (no error, all 30 single-bit, all
    435 double-bit error patterns): corrected / detected as required.
Gate 'csi2_units' (the exhaustive proofs are in formal/, gate 'csi2_formal').
"""
from __future__ import annotations

import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts")]
import csi2 as C  # noqa: E402
from gate import write_gate  # noqa: E402

OUT = os.path.join(ROOT, "build", "csi2_units")
N_PKT, N_HDR = 100_000, 100_000


def build(top, cpp, obj, extra=()):
    os.makedirs(obj, exist_ok=True)
    subprocess.run(["verilator", "--cc", "--exe", "--build", "-O3", "-Wno-fatal", "-Wno-lint", "-Wno-style",
                    "--top-module", top, "-Mdir", obj, "-j", "4", *extra, cpp, os.path.join(ROOT, "rtl", top + ".sv")],
                   check=True, stdout=subprocess.DEVNULL)
    return os.path.join(obj, "V" + top)


def parse(out):
    line = out.split("RESULT", 1)[1].split()
    return {k: int(v) for k, v in (kv.split("=") for kv in line)}


def emb_model_check(n_seeds=2000):
    """v2.1 embedded data (DT 0x12), packet / PHY model level: TX model frames with 0..3 embedded lines
    (1..100 B) -> lanes (random phase, skew, HS-trail) -> bursts -> rx_reference.  Per seed: the pixel
    stream equals the frame without embedded lines; the capture is the first embedded line of each
    frame (32 B, zero padded, WC, CRC ok); counters.  Every 4th seed corrupts one payload bit of an
    embedded line: CRC error counted, capture flagged, pixels unchanged."""
    import numpy as np
    bad = []
    lines = corrupted = 0
    for seed in range(n_seeds):
        rng = np.random.default_rng(300000 + seed)
        bits = int(rng.choice([8, 10, 12]))
        lanes = int(rng.choice([1, 2, 4]))
        W, H = 4 * int(rng.integers(1, 6)), int(rng.integers(2, 5))
        frames = [rng.integers(0, 1 << bits, (H, W)) for _ in range(2)]
        embs = [[list(rng.integers(0, 256, int(rng.integers(1, 101)))) for _ in range(int(rng.integers(0, 4)))]
                for _ in frames]
        pk, emb_idx = [], []
        for f, raw in enumerate(frames):
            for j, p in enumerate(C.frame_packets(raw, bits, frame_no=f + 1, emb=embs[f])):
                if 1 <= j <= len(embs[f]):
                    emb_idx.append(len(pk))
                pk.append(p)
        hit = None
        if seed % 4 == 0 and emb_idx:
            hit = emb_idx[int(rng.integers(0, len(emb_idx)))]
            pk[hit] = C.inject(pk[hit], "payload", rng)
            corrupted += 1
        trails = {}
        C.build_stream(pk, lanes, rng, trail_out=trails)
        bursts = C.bursts_from_packets(pk, lanes=lanes, trails=trails)
        caps = []
        beats, cnt, _ = C.rx_reference(bursts, dict(vc=0, dt=C.RAW_DT[bits], width=W, height=H), emb_out=caps)
        exp_beats = [(int(v), int(y == 0 and x == 0), int(x == W - 1))
                     for raw in frames for y in range(H) for x, v in enumerate(raw[y])]
        exp_caps = []
        for f in range(2):
            if embs[f]:
                e = embs[f][0]
                exp_caps.append(dict(data=(e + [0] * 32)[:32], wc=len(e), crc_ok=1, trail=0))
        lines += sum(len(e) for e in embs)
        prob = []
        if beats != exp_beats:
            prob.append("pixel stream")
        if [(c["data"], c["wc"]) for c in caps] != [(c["data"], c["wc"]) for c in exp_caps]:
            # a corrupted payload bit can change the captured bytes; only the CRC flag differs then
            if hit is None:
                prob.append("capture data")
        first_emb = {emb_idx[k] for k in range(len(emb_idx))
                     if k == 0 or emb_idx[k] - emb_idx[k - 1] > 1}
        exp_ok = [int(not (hit is not None and hit == i)) for i in sorted(first_emb)]
        if [c["crc_ok"] for c in caps] != exp_ok or any(c["trunc"] for c in caps):
            prob.append("capture flags")
        if cnt["emb"] != sum(len(e) for e in embs) or cnt["crc_err"] != int(hit is not None) or cnt["line_err"]:
            prob.append(f"counters {cnt}")
        if prob:
            bad.append((seed, prob))
    return dict(seeds=n_seeds, embedded_lines=lines, corrupted_seeds=corrupted, mismatches=len(bad), failed=bad[:5])


def yuv_model_check(n_seeds=2000):
    """v2.2 YUV422 8-bit (DT 0x1E), TX / RX model level: random {C, Y} frames -> UYVY packets -> lanes
    (random phase, skew, HS-trail) -> rx_reference.  Per seed: the wire bytes are U0 Y0 V0 Y1 ...
    (checked against an independent byte builder), the received beats rebuild the source bytes exactly,
    and a truncated line keeps only whole 2-pixel groups (every 3rd seed truncates one line)."""
    import numpy as np
    bad = []
    nbytes = 0
    for seed in range(n_seeds):
        rng = np.random.default_rng(400000 + seed)
        lanes = int(rng.choice([1, 2, 4]))
        W, H = 2 * int(rng.integers(1, 40)), int(rng.integers(1, 5))
        Y = rng.integers(0, 256, (H, W))
        U = rng.integers(0, 256, (H, W // 2))
        V = rng.integers(0, 256, (H, W // 2))
        # independent byte builder: the V4L2 UYVY layout Cb0 Y'0 Cr0 Y'1
        wire = [[b for i in range(W // 2) for b in (U[y, i], Y[y, 2 * i], V[y, i], Y[y, 2 * i + 1])]
                for y in range(H)]
        px = np.zeros((H, W), np.int64)
        px[:, 0::2] = (U << 8) | Y[:, 0::2]
        px[:, 1::2] = (V << 8) | Y[:, 1::2]
        prob = []
        if any(C.pack_line(px[y], 16) != [int(b) for b in wire[y]] for y in range(H)):
            prob.append("pack != UYVY")
        pk = C.frame_packets(px, 16)
        trunc = {}
        if seed % 3 == 0:
            ln = 1 + int(rng.integers(0, H))
            trunc[ln] = int(rng.integers(1, (4 + 2 * W) // lanes + 1))
        trails = {}
        C.build_stream(pk, lanes, rng, truncate=trunc, trail_out=trails)
        bursts = C.bursts_from_packets(pk, truncate=trunc, lanes=lanes, trails=trails)
        beats, cnt, _ = C.rx_reference(bursts, dict(vc=0, dt=C.DT_YUV422_8, width=W, height=H))
        exp = []
        sof = 1                                   # SOF goes to the first pixel actually delivered
        for y in range(H):
            line = [int(v) for v in px[y]]
            if (y + 1) in trunc:
                body = bursts[y + 1][4:]
                nb = min(len(body), 2 * W)
                line = line[:(nb // 4) * 2]
            exp += [(v, int(sof and i == 0), int(i == len(line) - 1)) for i, v in enumerate(line)]
            if line:
                sof = 0
        if beats != exp:
            prob.append("beats")
        rebuilt = [b for v, _, _ in beats for b in ((v >> 8) & 0xFF, v & 0xFF)]
        if not trunc and rebuilt != [int(b) for w_ in wire for b in w_]:
            prob.append("bytes")
        nbytes += len(rebuilt)
        if prob:
            bad.append((seed, prob))
    return dict(seeds=n_seeds, bytes=nbytes, mismatches=len(bad), failed=bad[:5])


def vcx_model_check(n_seeds=2000):
    """v2.6 VCX (UNVERIFIED ECC columns), TX / RX model level: two interleaved streams on two different
    4-bit VCs (same VC[1:0] in every 2nd seed, so only VCX tells them apart); the receiver set to
    either VC gets exactly that stream and counts the other one as VC_SKIP.  Every 4th seed also flips
    one of the 32 header bits of one packet (corrected)."""
    bad = []
    for seed in range(n_seeds):
        rng = np.random.default_rng(500000 + seed)
        bits, lanes = int(rng.choice([8, 10, 12, 16])), int(rng.choice([1, 2, 4]))
        W, H = 4 * int(rng.integers(1, 6)), int(rng.integers(1, 4))
        va = int(rng.integers(0, 16))
        vb = va ^ (4 * int(rng.integers(1, 4))) if seed % 2 else (va + int(rng.integers(1, 16))) % 16
        fr = {v: rng.integers(0, 1 << bits, (H, W)) for v in (va, vb)}
        pa, pb = (C.frame_packets(fr[v], bits, vc=v, frame_no=v + 1, vcx=True) for v in (va, vb))
        pk = [p for pair in zip(pa, pb) for p in pair]
        corr = int(seed % 4 == 0)
        if corr:
            i = int(rng.integers(0, len(pk)))
            pk[i] = C.flip_bits(pk[i], [int(rng.integers(0, 32))])
        trails = {}
        C.build_stream(pk, lanes, rng, trail_out=trails)
        bursts = C.bursts_from_packets(pk, lanes=lanes, trails=trails)
        for v in (va, vb):
            beats, cnt, fno = C.rx_reference(bursts, dict(vc=v, dt=C.RAW_DT[bits], width=W, height=H, vcx=True))
            exp = [(int(x), int(i == 0), int(i % W == W - 1)) for i, x in enumerate(fr[v].reshape(-1))]
            if beats != exp or fno != v + 1 or cnt["vc_skip"] != len(pa) or cnt["packets"] != 2 * len(pa) \
                    or cnt["ecc_corr"] != corr or cnt["ecc_bad"]:
                bad.append((seed, v, cnt))
    return dict(seeds=n_seeds, mismatches=len(bad), failed=bad[:5])


def main():
    res = {}
    ok = True
    for nb in (1, 2, 4):
        exe = build("csi2_crc", os.path.join(ROOT, "tb", "csi2", "unit_crc.cpp"), os.path.join(OUT, f"crc{nb}"),
                    (f"-GNB={nb}", f"-CFLAGS", f"-DNB={nb}"))
        dump = os.path.join(OUT, f"crc{nb}_dump.bin")
        p = subprocess.run([exe, str(N_PKT), str(1000 + nb), dump, "2000"], capture_output=True, text=True, check=True)
        r = parse(p.stdout)
        # cross-check the C++ serial model against the Python bitwise definition
        raw = open(dump, "rb").read()
        i = n = bad = 0
        while i < len(raw):
            ln = int.from_bytes(raw[i:i + 4], "little")
            d = raw[i + 4:i + 4 + ln]
            c = int.from_bytes(raw[i + 4 + ln:i + 6 + ln], "little")
            bad += C.crc16_bitwise(d) != c
            n += 1
            i += 6 + ln
        r.update(python_crosscheck_packets=n, python_crosscheck_mismatch=bad)
        res[f"crc_nb{nb}"] = r
        ok &= r["mismatches"] == 0 and r["spec_examples"] == 1 and r["packets"] >= N_PKT and bad == 0 and n > 0
        if nb > 1:
            ok &= r["nonmultiple"] > 0
    exe = build("csi2_ecc", os.path.join(ROOT, "tb", "csi2", "unit_ecc.cpp"), os.path.join(OUT, "ecc"))
    p = subprocess.run([exe, str(N_HDR), "77"], capture_output=True, text=True, check=True)
    r = parse(p.stdout)
    res["ecc"] = r
    ok &= r["headers"] >= N_HDR and r["bad_clean"] == 0 and r["bad_single"] == 0 and r["bad_double"] == 0 \
        and r["single"] == 30 * N_HDR and r["double"] == 435 * N_HDR
    # v2.6 VCX mode (UNVERIFIED D24 / D25 columns)
    ok &= r["vcx_bad_clean"] == r["vcx_bad_single"] == r["vcx_bad_double"] == r["vcx_bad_swap"] == 0 \
        and r["vcx_single"] == 32 * N_HDR and r["vcx_double"] == 496 * N_HDR
    vx = vcx_model_check()
    res["vcx_model"] = vx
    ok &= vx["mismatches"] == 0 and vx["seeds"] >= 1000
    em = emb_model_check()
    res["embedded_data_model"] = em
    ok &= em["mismatches"] == 0 and em["seeds"] >= 1000
    yv = yuv_model_check()
    res["yuv422_model"] = yv
    ok &= yv["mismatches"] == 0 and yv["seeds"] >= 1000
    py = C.self_check()
    res["golden_self_check"] = py
    ok &= all(py.values())
    e = res["ecc"]
    write_gate("csi2_units", ok, res,
               f"CRC-16 RTL (8/16/32 bit per clock) == bit-serial model on {3 * N_PKT:,} random packets (1..4096 B), "
               f"spec examples 0x00F0 / 0xE569 ok; header ECC on {e['headers']:,} headers x 30 single + 435 double "
               f"errors: {e['bad_single']} / {e['bad_double']} failures; embedded data (DT 0x12) TX/RX model on "
               f"{em['seeds']} seeds ({em['embedded_lines']} lines, {em['corrupted_seeds']} with a corrupted line): "
               f"{em['mismatches']} mismatches; YUV422 8-bit (UYVY) model on {yv['seeds']} seeds "
               f"({yv['bytes']} bytes): {yv['mismatches']} mismatches; VCX mode (UNVERIFIED D24 / D25 columns): "
               f"{e['headers']:,} headers x 32 single + 496 double errors, "
               f"{e['vcx_bad_single']} / {e['vcx_bad_double']} failures, model on {vx['seeds']} seeds: "
               f"{vx['mismatches']} mismatches")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
