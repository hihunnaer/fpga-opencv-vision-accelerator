"""Compile a v2.0 graph program (Net-ViT) and verify the emitted images with the tiled executor.

usage: python -m compiler.build_vit models/net_vit.tflite data/mnist.npz build/prog_vit_b [--readback 50] [--n 0]

Writes desc.hex (256 b), wsram.hex, psram.hex, lut.hex, aconst.hex, meta.json (per-layer fields, cycles,
useful MACs), expected.bin (int_ref) and tiled_check.json: tiled executor == int_ref on every logit of every
image and on every TFLite op output tensor (read back through the index maps) of the first --readback images.
Exit 1 on any mismatch.
"""
import argparse
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.emit import write_hex  # noqa: E402
from compiler.tflite_graph import parse_graph  # noqa: E402
from compiler.vit_compile import (OPN, VitMachine, compile_graph, layer_cycles_v2, unpack_desc2,  # noqa: E402
                                  useful_macs)
from golden import int_ref  # noqa: E402


def read_view(mach, P, view):
    """TFLite tensor value (q domain) from the machine's ASRAM banks through its index map."""
    sid, idx = view
    s = P.storages[sid]
    flat = mach.bank[s.bank][s.off:s.off + s.words].reshape(-1)
    return flat[idx] - 128


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tflite")
    ap.add_argument("data")
    ap.add_argument("outdir")
    ap.add_argument("--readback", type=int, default=50)
    ap.add_argument("--n", type=int, default=0)
    a = ap.parse_args()
    G = parse_graph(a.tflite)
    P = compile_graph(G)
    os.makedirs(a.outdir, exist_ok=True)
    write_hex(os.path.join(a.outdir, "desc.hex"), P.descs, 64)
    write_hex(os.path.join(a.outdir, "wsram.hex"), P.wsram, 16)
    write_hex(os.path.join(a.outdir, "psram.hex"), P.psram, 17)
    write_hex(os.path.join(a.outdir, "lut.hex"), [int(v) & 0xFF for v in P.lut[:P.n_lut].reshape(-1)], 2)
    cw = []
    for b, off, words in P.consts:
        for i, wv in enumerate(words):
            v = 0
            for c in range(8):
                v |= int(wv[c]) << (8 * c)
            cw.append((b << 12) | (off + i))
            cw.append(v)
    write_hex(os.path.join(a.outdir, "aconst.hex"), cw, 16)
    write_hex(os.path.join(a.outdir, "exp.hex"), [int(v) & 0xFFFFFFFF for v in P.exp[:P.n_exp].reshape(-1)], 8)
    # readback (RTL harness): after the last layer writing a storage tensor, its words under the valid-lane mask
    rb_sid = {li: sid for sid, li in P.sid_writer.items()}
    os.makedirs(os.path.join(a.outdir, "inter"), exist_ok=True)

    d = np.load(a.data)
    x, y = d["x_test"], d["y_test"]
    if a.n:
        x, y = x[:a.n], y[:a.n]
    var = os.environ.get("NPU_VARIANT", "B")
    layers = []
    tot = 0
    for dd, v in zip(P.dicts, P.descs):
        u = unpack_desc2(v)
        c = layer_cycles_v2(u, var)
        mac = useful_macs(dd, G)
        tot += c["total"]
        li = len(layers)
        s = P.storages[rb_sid[li]] if li in rb_sid else None
        layers.append(dict(kind=dd["kind"], op=OPN[u["op"]], tflite_op=None, H=u["H"], W=u["W"],
                           Cin=u["Cin"], Cout=u["Cout"], cycles=c, useful_macs=mac,
                           util=mac / (64.0 * c["total"]) if mac else 0.0,
                           dst="RESULT" if u["dst"] == 2 else ("AB"[s.bank] if s is not None else "NONE"),
                           dst_off=s.off if s is not None else 0, rb=int(s is not None)))
    # TFLite op of each layer (a BATCH_MATMUL maps to WCOPY + MM per head; the last MM carries the op)
    for P_ in G["ops"]:
        if P_["idx"] in P.layer_of_op:
            layers[P.layer_of_op[P_["idx"]]]["tflite_op"] = P_["op"]
            layers[P.layer_of_op[P_["idx"]]]["tflite_idx"] = P_["idx"]
    mach = VitMachine(P)
    exp = np.zeros((len(x), 11), np.int8)
    bad = 0
    inter_bad = inter_n = inter_el = 0
    checked_ops = [P_ for P_ in G["ops"] if P_["out"] in P.views]
    for i in range(len(x)):
        mach.load_image(x[i])
        if i < a.readback:
            ref, env = int_ref.run_graph(G, x[i], return_env=True)
            # run layer by layer; after the layer that writes an op's output, compare that op's tensor
            # every op output (RESHAPE / TRANSPOSE included: index-map views of their source storage) is read
            # back right after the last layer that writes its storage
            ready = {}
            for P_ in checked_ops:
                ready.setdefault(P.sid_writer[P.views[P_["out"]][0]], []).append(P_)
            got = None
            for li in range(len(P.dicts)):
                r = mach.run_layer(li)
                if r is not None:
                    got = r
                for P_ in ready.get(li, []):
                    v = read_view(mach, P, P.views[P_["out"]]).reshape(env[P_["out"]].shape)
                    inter_bad += int(np.count_nonzero(v != env[P_["out"]]))
                    inter_n += 1
                    inter_el += v.size
                if li in rb_sid:
                    s = P.storages[rb_sid[li]]
                    mach.bank[s.bank][s.off:s.off + s.words].astype(np.uint8).tofile(
                        os.path.join(a.outdir, "inter", f"img{i}_l{li}.bin"))
                    if i == 0:
                        m = (np.arange(s.CG * 8)[None, :] < s.C).repeat(s.R, 0).astype(np.uint8) * 0xFF
                        m.tofile(os.path.join(a.outdir, "inter", f"mask_l{li}.bin"))
        else:
            ref = int_ref.run_graph(G, x[i])
            got = mach.run()
        bad += int(np.count_nonzero(got != ref))
        exp[i, 0] = int(np.argmax(ref))
        exp[i, 1:] = ref
    x.astype(np.uint8).tofile(os.path.join(a.outdir, "images.bin"))
    exp.tofile(os.path.join(a.outdir, "expected.bin"))
    H, W = G["input_hw"]
    meta = dict(source=os.path.relpath(a.tflite, ROOT), num_layers=len(P.dicts), n_images=int(len(x)),
                H=int(H), W=int(W), n_classes=10, readback=int(min(a.readback, len(x))), desc_bits=256,
                lut_entries=int(P.n_lut) * 256, exp_entries=int(P.n_exp) * 256,
                wsram_words=len(P.wsram), psram_entries=len(P.psram), lut_slots=int(P.n_lut),
                const_words=int(sum(len(w) for _, _, w in P.consts)), total_cycles=tot, layers=layers)
    json.dump(meta, open(os.path.join(a.outdir, "meta.json"), "w"), indent=1)
    chk = dict(n_images=int(len(x)), tiled_vs_intref_logit_mismatch=bad, inter_images=int(min(a.readback, len(x))),
               inter_tensors=inter_n, inter_elements=inter_el, inter_mismatch=inter_bad,
               intref_acc=float(np.mean(exp[:, 0] == y)), layers=len(P.dicts), total_cycles=tot,
               wsram_words=len(P.wsram), psram_entries=len(P.psram), lut_slots=int(P.n_lut))
    json.dump(chk, open(os.path.join(a.outdir, "tiled_check.json"), "w"), indent=1)
    print(json.dumps(chk))
    sys.exit(1 if bad or inter_bad else 0)


if __name__ == "__main__":
    main()
