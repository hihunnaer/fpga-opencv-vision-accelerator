"""Compile a v2.1 MobileNetV2 program and verify the emitted images with the tiled executor.

usage: python -m compiler.build_mbv2 MODEL.tflite data/shapes.npz OUTDIR [--n N] [--tiled K] [--lazy K2]
                                     [--readback R] [--lat L] [--ival P] [--nodb] [--hw HW]

Writes desc.hex (256-bit descriptors), dram_init.bin (weight / parameter segments: u32 word address, u32 count,
count x u64), images.bin (u8 HWC), expected.bin (class + int8 logits of int_ref), hashes.bin (per image, per
tensor: 64-bit position-keyed hash of the valid bytes of every activation tensor as int_ref computes it, in the
DRAM HWC8 layout), inter/img{i}_t{k}.bin + mask_t{k}.bin (byte images of every tensor for the first R images),
meta.json (descriptors with model cycles for DRAM latency L / beat interval P, tensors, per-layer table) and
tiled_check.json (eager executor on K images and lazy-DMA executor on K2 images == int_ref on every logit and
every tensor). Exit 1 on any mismatch.
"""
import argparse
import json
import os
import struct
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.emit import write_hex  # noqa: E402
from compiler.mbv2_compile import (Machine21, compile_mbv2, program_timing, unpack21, compute_body_cycles,  # noqa: E402
                                   OPC)
from compiler.tflite_graph import parse_graph  # noqa: E402
from golden import int_ref  # noqa: E402

_KCACHE = {}


def hkeys(n):
    """splitmix64(i) for i < n (uint64, wrapping)."""
    if n not in _KCACHE:
        with np.errstate(over="ignore"):
            z = np.arange(n, dtype=np.uint64) + np.uint64(0x9E3779B97F4A7C15)
            z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
            z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
            _KCACHE[n] = z ^ (z >> np.uint64(31))
    return _KCACHE[n]


def tensor_words(u8_hwc, CG):
    """HWC uint8 -> (H*W*CG, 8) words (pad lanes 0) and the valid-lane mask."""
    H, W, C = u8_hwc.shape
    w = np.zeros((H * W, CG * 8), np.uint64)
    w[:, :C] = u8_hwc.reshape(H * W, C)
    m = np.zeros((H * W, CG * 8), bool)
    m[:, :C] = True
    return w.reshape(-1, 8), m.reshape(-1, 8)


def thash(words, mask):
    k = hkeys(words.size)
    with np.errstate(over="ignore"):
        v = (words.reshape(-1) + np.uint64(1)) * k
    return int(np.sum(v[mask.reshape(-1)], dtype=np.uint64))


def layer_tensors(P, G):
    """(tensor id, model layer index or -1 for the input) of every DRAM activation tensor, in layer order."""
    out = [(G["input"], -1)]
    for li, L in enumerate(P.ML):
        if L["kind"] != "FC":
            out.append((L["out"], li))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tflite")
    ap.add_argument("data")
    ap.add_argument("outdir")
    ap.add_argument("--n", type=int, default=0)
    ap.add_argument("--tiled", type=int, default=20)
    ap.add_argument("--lazy", type=int, default=10)
    ap.add_argument("--readback", type=int, default=50)
    ap.add_argument("--lat", type=int, default=20)
    ap.add_argument("--ival", type=int, default=1)
    ap.add_argument("--nodb", action="store_true")
    ap.add_argument("--hw", type=int, default=0, help="resample the 96x96 images to HW (variants)")
    a = ap.parse_args()
    blob = open(a.tflite, "rb").read()
    G = parse_graph(blob, v21=True)
    P = compile_mbv2(G, db=not a.nodb)
    os.makedirs(os.path.join(a.outdir, "inter"), exist_ok=True)
    write_hex(os.path.join(a.outdir, "desc.hex"), P.descs, 64)
    # v2.2: elementwise tables (HARD_SWISH / LOGISTIC / TANH / scalar MUL), slot k at table address 256 k
    write_hex(os.path.join(a.outdir, "lut.hex"), [int(v) & 0xFF for v in P.lut[:max(P.n_lut, 1)].reshape(-1)], 2)
    with open(os.path.join(a.outdir, "dram_init.bin"), "wb") as f:
        for addr, w in P.dram:
            f.write(struct.pack("<II", addr, len(w)))
            f.write(np.asarray(w, np.uint64).tobytes())
    var = os.environ.get("NPU_VARIANT", "B")
    cyc, det = program_timing(P, a.lat, a.ival, var)
    us = [unpack21(v) for v in P.descs]
    descs = []
    for i, (d, u, c) in enumerate(zip(P.dicts, us, cyc)):
        e = dict(kind=d["kind"], op=int(u["op"]), layer=int(d["layer"]), cycles=dict(total=int(c)),
                 stall=int(det["det"][i]["stall"]), body=int(det["det"][i]["body"]))
        if d["kind"] == "DMA":
            e.update(mem="ABWP"[u["dma_mem"]], dir=int(u["dma_dir"]), len=int(u["dma_len"]))
        else:
            e.update(H=int(u["H"]), W=int(u["W"]), Cin=int(u["Cin"]), Cout=int(u["Cout"]), wait=int(u["wait_en"]),
                     wait_n=int(u["wait_n"]))
            _, cc = compute_body_cycles(u, var)
            e["mac_active"] = int(cc.get("mac_active", 0))
        descs.append(e)
    tens = layer_tensors(P, G)
    tlist = [dict(tensor=int(t), layer=int(li), dram=int(P.tensors[t]["dram"]), words=int(P.tensors[t]["words"]),
                  H=int(P.tensors[t]["H"]), W=int(P.tensors[t]["W"]), C=int(P.tensors[t]["C"]),
                  op=(P.ML[li]["kind"] if li >= 0 else "INPUT")) for t, li in tens]
    d = np.load(a.data)
    x, y = d["x_test"], d["y_test"]
    if a.hw and a.hw != x.shape[1]:
        idx = np.arange(a.hw) * x.shape[1] // a.hw
        x = x[:, idx][:, :, idx]
    if a.n:
        x, y = x[:a.n], y[:a.n]
    ncls = P.ML[-1]["Cout"]
    exp = np.zeros((len(x), 1 + ncls), np.int8)
    hashes = np.zeros((len(x), len(tens)), np.uint64)
    bad_tiled = bad_lazy = inter_bad = inter_el = 0
    max_out = 0
    for i in range(len(x)):
        ref, env = int_ref.run_graph(G, x[i], return_env=True)
        exp[i, 0] = int(np.argmax(ref))
        exp[i, 1:] = ref
        for k, (t, li) in enumerate(tens):
            T = P.tensors[t]
            u8 = (env[t].reshape(T["H"], T["W"], T["C"]) + 128).astype(np.uint64)
            w, m = tensor_words(u8, T["CG"])
            hashes[i, k] = thash(w, m)
            if i < a.readback:
                w.astype(np.uint8).tofile(os.path.join(a.outdir, "inter", f"img{i}_t{k}.bin"))
                if i == 0:
                    (m.astype(np.uint8) * 0xFF).tofile(os.path.join(a.outdir, "inter", f"mask_t{k}.bin"))
        for lazy, nmax in ((False, a.tiled), (True, a.lazy)):
            if i >= nmax:
                continue
            mach = Machine21(P, lazy=lazy)
            mach.load_input(x[i])
            got = mach.run()
            nb = int(np.count_nonzero(np.asarray(got) != ref))
            for t, li in tens:
                T = P.tensors[t]
                v = mach.tensor_u8(t).astype(np.int64) - 128
                e = env[t].reshape(v.shape)
                nb += int(np.count_nonzero(v != e))
                inter_el += v.size
            if lazy:
                bad_lazy += nb
                max_out = max(max_out, mach.max_out)
            else:
                bad_tiled += nb
        if i % 100 == 0:
            print(f"image {i}: tiled bad {bad_tiled} lazy bad {bad_lazy}", flush=True)
    # TFLite BUILTIN_REF logits of the very same input tensors (G1 / G3 compare the RTL output with these directly)
    import tensorflow as tf
    it = tf.lite.Interpreter(model_content=blob,
                             experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
    it.allocate_tensors()
    ii, oi = it.get_input_details()[0]["index"], it.get_output_details()[0]["index"]
    refl = np.zeros((len(x), ncls), np.int8)
    for i in range(len(x)):
        it.set_tensor(ii, (x[i].astype(np.int16) - 128).astype(np.int8)[None])
        it.invoke()
        refl[i] = it.get_tensor(oi)[0]
    ref_mm = int(np.count_nonzero(refl != exp[:, 1:]))
    refl.tofile(os.path.join(a.outdir, "ref.bin"))
    x.astype(np.uint8).tofile(os.path.join(a.outdir, "images.bin"))
    exp.tofile(os.path.join(a.outdir, "expected.bin"))
    hashes.tofile(os.path.join(a.outdir, "hashes.bin"))
    # per model layer summary (DRAM traffic, cycles, buffers) for the perf report
    nl = len(P.ML)
    per = [dict(kind=L["kind"], k=int(L.get("k", 3 if L["kind"] in ("CONV3", "DW") else 1)), tflite_op=int(L["P"]["idx"]),
                tflite_name=L["P"]["op"], H=L["H"], W=L["W"], Cin=L["Cin"], Cout=L["Cout"],
                Ho=L["Ho"], Wo=L["Wo"], cycles=0, mac_active=0, compute_cycles=0, dma_desc_cycles=0, stall=0,
                dram_rd_bytes=0, dram_wr_bytes=0, w_bytes=0, act_bytes=0, steps=0) for L in P.ML]
    for d_, e in zip(descs, P.dicts):
        L = per[e["layer"]]
        L["cycles"] += d_["cycles"]["total"]
        L["stall"] += d_["stall"]
        if d_["kind"] == "DMA":
            L["dma_desc_cycles"] += d_["cycles"]["total"]
            nbytes = 8 * d_["len"]
            if d_["dir"]:
                L["dram_wr_bytes"] += nbytes
            else:
                L["dram_rd_bytes"] += nbytes
            if d_["mem"] in "WP":
                L["w_bytes"] += nbytes
            else:
                L["act_bytes"] += nbytes
        else:
            L["compute_cycles"] += d_["body"]
            L["mac_active"] += d_["mac_active"]
            L["steps"] += 1
    for L, ML in zip(per, P.ML):
        k = L["kind"]
        if k in ("CONV3",):
            L["macs"] = L["Ho"] * L["Wo"] * L["Cout"] * 9 * L["Cin"]
        elif k == "DW":
            L["macs"] = L["Ho"] * L["Wo"] * L["Cout"] * ML.get("k", 3) ** 2
        elif k in ("PW", "FC"):
            L["macs"] = L["Ho"] * L["Wo"] * L["Cout"] * L["Cin"]
        else:
            L["macs"] = 0
        L["util"] = L["macs"] / (64.0 * L["cycles"]) if L["cycles"] else 0.0
        L["dram_bytes"] = L["dram_rd_bytes"] + L["dram_wr_bytes"]
        L["ai"] = L["macs"] / L["dram_bytes"] if L["dram_bytes"] else 0.0
    meta = dict(source=os.path.relpath(a.tflite, ROOT), kind="mbv2", num_layers=len(P.descs), n_images=int(len(x)),
                H=int(P.input["H"]), W=int(P.input["W"]), C=int(P.input["C"]), n_classes=int(ncls),
                input_dram=int(P.input["dram"]), input_words=int(P.input["words"]), dram_words=int(P.dram_words),
                desc_bits=256, n_lut=int(P.n_lut), dram_lat=a.lat, dram_ival=a.ival, db=not a.nodb, n_dma=int(P.n_dma),
                readback=int(min(a.readback, len(x))), total_cycles=int(sum(cyc)), layers=descs, tensors=tlist,
                model_layers=per, cfg=P.cfg)
    json.dump(meta, open(os.path.join(a.outdir, "meta.json"), "w"), indent=1)
    chk = dict(n_images=int(len(x)), tiled_images=int(min(a.tiled, len(x))), lazy_images=int(min(a.lazy, len(x))),
               tiled_mismatch=bad_tiled, lazy_mismatch=bad_lazy, tensor_elements=int(inter_el),
               lazy_max_outstanding=int(max_out), descriptors=len(P.descs), dma_commands=int(P.n_dma),
               total_cycles=int(sum(cyc)), intref_acc=float(np.mean(exp[:, 0] == y)), tensors=len(tens),
               intref_vs_ref_logit_mismatch=ref_mm, ref_acc=float(np.mean(np.argmax(refl, 1) == y)))
    json.dump(chk, open(os.path.join(a.outdir, "tiled_check.json"), "w"), indent=1)
    print(json.dumps(chk))
    sys.exit(1 if bad_tiled or bad_lazy or ref_mm else 0)


if __name__ == "__main__":
    main()
