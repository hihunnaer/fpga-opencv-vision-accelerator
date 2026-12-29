"""Aggregate every gate into reports/summary.json. Exit 1 if any gate fails or is missing.

The RTL-vs-TFLite comparison is done here directly (RTL output file vs the BUILTIN_REF
logits saved by golden/tflite_selfcheck.py), not via int_ref, so the headline claim
'RTL == TFLite REF' does not depend on int_ref being right.
"""
import json
import os
import re
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VARIANT = os.environ.get("NPU_VARIANT", "B")
SFX = "_b" if VARIANT == "B" else ""
B = os.path.join(ROOT, "build")
R = os.path.join(ROOT, "reports")
gates = {}
info = {}


def gate(name, ok, **kw):
    gates[name] = dict(pass_=bool(ok), **kw)


def load(p):
    p = os.path.join(ROOT, p)
    return json.load(open(p)) if os.path.exists(p) else None


def rtl_entry(net):
    import glob
    for p in sorted(glob.glob(os.path.join(B, "*_rtl_result.json"))):
        j = json.load(open(p))
        for k in ("prog", "prog2", "prog3", "prog4"):
            if isinstance(j.get(k), dict) and j[k].get("name") == f"prog_{net}{SFX}":
                return j[k]
    return None


# 1. int_ref == TFLite REF
sc = load("reports/tflite_selfcheck.json")
for net in ("m", "w", "ds", "vit"):
    r = (sc or {}).get("results", {}).get(net)
    gate(f"intref_eq_tflite_ref_{net}", r and r["intref_vs_ref_logit_mismatch"] == 0 and r["inter_mismatch"] == 0
         and r["n_images"] == 2000 and r["inter_images"] >= 50,
         logits=r and r["n_logits"], mismatches=r and r["intref_vs_ref_logit_mismatch"],
         inter_tensors=r and r["inter_tensors"], inter_mismatch=r and r["inter_mismatch"])
    if r:
        info[f"tflite_self_disagreement_{net}"] = dict(auto_vs_ref=r["auto_vs_ref_logits"],
                                                       nodelegate_vs_ref=r["nodel_vs_ref_logits"],
                                                       argmax_changes=r["auto_vs_ref_argmax"] + r["nodel_vs_ref_argmax"])

# 2. tiled executor == int_ref
for net in ("m", "w", "ds"):
    t = load(f"build/prog_{net}{SFX}/tiled_check.json")
    gate(f"tiled_exec_eq_intref_{net}", t and t["n_images"] == 2000 and t["tiled_vs_intref_logit_mismatch"] == 0
         and t["inter_mismatch"] == 0, **(t or {}))

# 2b. v2.0 Net-ViT graph program: tiled executor of the emitted images == int_ref (no RTL run yet)
t = load(f"build/prog_vit{SFX}/tiled_check.json")
gate("tiled_exec_eq_intref_vit", t and t["n_images"] == 2000 and t["tiled_vs_intref_logit_mismatch"] == 0
     and t["inter_mismatch"] == 0 and t["inter_images"] >= 50, **(t or {}))

# 3. RTL == int_ref (harness) and RTL == TFLite REF (direct) and accuracy
acc = load("models/accuracy.json") or {}
for net in ("m", "w", "ds"):
    e = rtl_entry(net)
    gate(f"rtl_eq_intref_{net}", e and e["images"] == 2000 and e["class_mismatch"] == 0 and e["logit_mismatch"] == 0,
         images=e and e["images"], class_mismatch=e and e["class_mismatch"], logit_mismatch=e and e["logit_mismatch"])
    meta_n = load(f"build/prog_{net}{SFX}/meta.json") or {"layers": []}
    n_inter = sum(1 for L in meta_n["layers"] if L["dst"] != "RESULT")
    gate(f"rtl_readback_{net}", e and e["readback_mismatch"] == 0 and e["readback_layers"] == 50 * n_inter > 0,
         layers=e and e["readback_layers"], mismatch=e and e["readback_mismatch"])
    model_ok = bool(meta_n["layers"]) and all(isinstance(L.get("cycles"), dict) for L in meta_n["layers"])
    gate(f"rtl_perf_eq_model_{net}", model_ok and e and e["perf_checks"] > 0 and e["perf_mismatch"] == 0
         and e["perf_layer"] == [L["cycles"]["total"] for L in meta_n["layers"]],
         checks=e and e["perf_checks"], perf_layer=e and e["perf_layer"], total=e and e["perf_total"])
    ref_p = os.path.join(B, "golden", f"net_{net}_ref.npy")
    out_p = os.path.join(B, f"prog_{net}{SFX}_rtl_out.bin")
    meta = load(f"build/prog_{net}{SFX}/meta.json")
    if os.path.exists(ref_p) and os.path.exists(out_p) and meta:
        ref = np.load(ref_p)
        out = np.fromfile(out_p, np.int8).reshape(meta["n_images"], -1).astype(np.int64)
        y = np.fromfile(os.path.join(B, f"prog_{net}{SFX}", "labels.bin"), np.int32)
        logit_bad = int(np.count_nonzero(out[:, 1:] != ref))
        cls_bad = int(np.count_nonzero(out[:, 0] != ref.argmax(1)))
        rtl_acc = float(np.mean(out[:, 0] == y))
        ref_acc = float(np.mean(ref.argmax(1) == y))
        gate("netds_rtl_eq_tflite_ref" if net == "ds" else f"rtl_eq_tflite_ref_{net}", logit_bad == 0 and cls_bad == 0 and ref.shape[0] == 2000,
             logits=int(ref.size), logit_mismatch=logit_bad, class_mismatch=cls_bad)
        a = acc.get(f"net_{net}", {})
        floor = 0.975 if net in ("m", "ds") else 0.95
        gate(f"accuracy_{net}", rtl_acc == ref_acc and rtl_acc >= floor and
             (net != "m" or a.get("float_acc", 0) - a.get("int8_ref_acc", 0) <= 0.01),
             rtl_top1=rtl_acc, tflite_ref_top1=ref_acc, float_top1=a.get("float_acc"), floor=floor)
    else:
        gate("netds_rtl_eq_tflite_ref" if net == "ds" else f"rtl_eq_tflite_ref_{net}", False,
             reason="missing RTL output or REF logits")

# 3-v2.0: Net-ViT (tiny Vision Transformer) as the fourth program on the same bitstream, no reset
e = rtl_entry("vit")
mv = load(f"build/prog_vit{SFX}/meta.json") or {"layers": []}
gate("rtl_eq_intref_vit", e and e["images"] == 2000 and e["class_mismatch"] == 0 and e["logit_mismatch"] == 0,
     images=e and e["images"], class_mismatch=e and e["class_mismatch"], logit_mismatch=e and e["logit_mismatch"])
n_rb = sum(1 for L in mv["layers"] if L.get("rb"))
gate("rtl_readback_vit", e and e["readback_mismatch"] == 0 and e["readback_missing"] == 0
     and e["readback_layers"] == 50 * n_rb > 0, layers=e and e["readback_layers"], mismatch=e and e["readback_mismatch"])
gate("rtl_perf_eq_model_vit", bool(mv["layers"]) and e and e["perf_checks"] > 0 and e["perf_mismatch"] == 0
     and e["perf_layer"] == [L["cycles"]["total"] for L in mv["layers"]],
     checks=e and e["perf_checks"], total=e and e["perf_total"], layers=len(mv["layers"]))
ref_p = os.path.join(B, "golden", "net_vit_ref.npy")
out_p = os.path.join(B, f"prog_vit{SFX}_rtl_out.bin")
if os.path.exists(ref_p) and os.path.exists(out_p) and mv.get("n_images"):
    ref = np.load(ref_p)
    out = np.fromfile(out_p, np.int8).reshape(mv["n_images"], -1).astype(np.int64)
    y = np.load(os.path.join(ROOT, "data", "mnist.npz"))["y_test"]
    logit_bad = int(np.count_nonzero(out[:, 1:] != ref))
    cls_bad = int(np.count_nonzero(out[:, 0] != ref.argmax(1)))
    rtl_acc, ref_acc = float(np.mean(out[:, 0] == y)), float(np.mean(ref.argmax(1) == y))
    gate("rtl_eq_tflite_ref_vit", logit_bad == 0 and cls_bad == 0 and ref.shape[0] == 2000,
         logits=int(ref.size), logit_mismatch=logit_bad, class_mismatch=cls_bad)
    a = acc.get("net_vit", {})
    gate("accuracy_vit", rtl_acc == ref_acc and ref_acc >= 0.96, rtl_top1=rtl_acc, tflite_ref_top1=ref_acc,
         float_top1=a.get("float_acc"), floor=0.96)
else:
    gate("rtl_eq_tflite_ref_vit", False, reason="missing RTL output or REF logits")
if e and mv["layers"]:
    info["netvit_perf_layer"] = e["perf_layer"]

# 3-v2.1: MobileNetV2 (weights + activations in DRAM, DMA with double buffering)
r = (sc or {}).get("results", {}).get("mbv2")
gate("intref_eq_tflite_ref_mbv2", r and r["intref_vs_ref_logit_mismatch"] == 0 and r["inter_mismatch"] == 0
     and r["n_images"] == 1000 and r["inter_images"] >= 50, logits=r and r["n_logits"],
     mismatches=r and r["intref_vs_ref_logit_mismatch"], inter_tensors=r and r["inter_tensors"],
     inter_mismatch=r and r["inter_mismatch"])
mr = load("reports/mbv2_rounding.json") or {}
gate("mbv2_rounding_measured", bool(mr) and mr.get("adopted_exact") is True, adopted_exact=mr.get("adopted_exact"))


def newer(a, b):
    """a was written after b (RTL results must postdate the compiled program they claim to check; review R4)."""
    pa, pb = os.path.join(ROOT, a), os.path.join(ROOT, b)
    return os.path.exists(pa) and os.path.exists(pb) and os.path.getmtime(pa) >= os.path.getmtime(pb)


def mb_entry(path, key="mbv2"):
    j = load(path) or {}
    e = j.get(key) if isinstance(j.get(key), dict) else None
    if e and not newer(path, os.path.join(os.path.relpath(e["dir"], ROOT) if os.path.isabs(e["dir"]) else e["dir"],
                                          "meta.json")):
        return None
    return e


def mb_ok(e, n, perf=True):
    return bool(e) and e["images"] == n and e["class_mismatch"] == 0 and e["logit_mismatch"] == 0 \
        and e["tensor_hash_mismatch"] == 0 and e["readback_mismatch"] == 0 and e["timeouts"] == 0 \
        and e["tensors"] > 0 and (not perf or (e["perf_checks"] > 0 and e["perf_mismatch"] == 0
                                               and e["perf_total_mismatch"] == 0 and e["cycles_per_inf"] == e["model_cycles"]))


def mb_ref(prog, n):
    """RTL logits (harness output) vs TFLite BUILTIN_REF logits of the same inputs (compiler/build_mbv2.py)."""
    d = os.path.join(B, prog)
    meta = load(f"build/{prog}/meta.json")
    if not (meta and os.path.exists(os.path.join(d, "rtl_out.bin")) and os.path.exists(os.path.join(d, "ref.bin"))
            and newer(f"build/{prog}/rtl_out.bin", f"build/{prog}/meta.json")):
        return None
    nc = meta["n_classes"]
    out = np.fromfile(os.path.join(d, "rtl_out.bin"), np.int8).reshape(-1, 1 + nc).astype(np.int64)
    ref = np.fromfile(os.path.join(d, "ref.bin"), np.int8).reshape(-1, nc).astype(np.int64)
    if out.shape[0] != n or ref.shape[0] != n:
        return None
    return dict(images=n, logits=int(ref.size), logit_mismatch=int(np.count_nonzero(out[:, 1:] != ref)),
                class_mismatch=int(np.count_nonzero(out[:, 0] != ref.argmax(1))))


# G1: 1000 images, fifth program on the same bitstream after Net-M / Net-W / Net-DS / Net-ViT, no reset
em = mb_entry(f"build/prog_m{SFX}_rtl_result.json")
mm_ = load(f"build/prog_mbv2{SFX}/meta.json") or {}
tc = load(f"build/prog_mbv2{SFX}/tiled_check.json") or {}
gate("tiled_exec_eq_intref_mbv2", tc.get("n_images") == 1000 and tc.get("tiled_mismatch") == 0
     and tc.get("lazy_mismatch") == 0 and tc.get("intref_vs_ref_logit_mismatch") == 0, **tc)
gate("mbv2_rtl_eq_intref_all_tensors", mb_ok(em, 1000) and em["readback_tensors"] >= 50 * len(mm_.get("tensors", [1])),
     **(em or {}))
rr = mb_ref(f"prog_mbv2{SFX}", 1000)
y_sh = np.load(os.path.join(ROOT, "data", "shapes.npz"))["y_test"] if os.path.exists(os.path.join(ROOT, "data", "shapes.npz")) else None
if rr and y_sh is not None:
    out = np.fromfile(os.path.join(B, f"prog_mbv2{SFX}", "rtl_out.bin"), np.int8).reshape(1000, -1)
    rr["rtl_top1"] = float(np.mean(out[:, 0] == y_sh[:1000]))
gate("mbv2_rtl_eq_tflite_ref", rr and rr["logit_mismatch"] == 0 and rr["class_mismatch"] == 0, **(rr or {}))
# G2: random DRAM latency / beat gaps + random stream back-pressure, 5 seeds (data only: cycles are not fixed)
seeds = [mb_entry(f"build/mbv2_rnd_seed{s}{SFX}.json") for s in (11, 12, 13, 14, 15)]
gate("mbv2_random_dram_backpressure_5_seeds", all(mb_ok(e, 60, perf=False) for e in seeds),
     images=[e and e["images"] for e in seeds], tensors=sum(e["tensors"] for e in seeds if e),
     cycles=[e and e["cycles_per_inf"] for e in seeds])
# G3: two random MobileNetV2 variants, compiled automatically, RTL == TFLite REF, cycles == model
for v in ("v1", "v3"):
    e = mb_entry(f"build/mbv2{v}{SFX}_rtl_result.json")
    rv = mb_ref(f"prog_mbv2{v}{SFX}", 200)
    gate(f"mbv2_variant_{v}", mb_ok(e, 200) and rv and rv["logit_mismatch"] == 0 and rv["class_mismatch"] == 0,
         rtl=e and dict(cycles=e["cycles_per_inf"], tensors=e["tensors"]), ref=rv)
# cycle model exact for other DRAM / prefetch configurations
for k in ("nodb", "slow"):
    e = mb_entry(f"build/mbv2{k}{SFX}_rtl_result.json")
    gate(f"mbv2_cycles_eq_model_{k}", mb_ok(e, 20), cycles=e and e["cycles_per_inf"], model=e and e["model_cycles"])
# 3-v2.2: MobileNetV3-Small (HARD_SWISH / squeeze-and-excite MUL / MEAN, 5x5 depthwise), sixth program, no reset
r = (sc or {}).get("results", {}).get("mbv3")
gate("intref_eq_tflite_ref_mbv3", r and r["intref_vs_ref_logit_mismatch"] == 0 and r["inter_mismatch"] == 0
     and r["n_images"] == 1000 and r["inter_images"] >= 50, logits=r and r["n_logits"],
     mismatches=r and r["intref_vs_ref_logit_mismatch"], inter_tensors=r and r["inter_tensors"],
     inter_mismatch=r and r["inter_mismatch"])
mh = (load("reports/mbv3_health.json") or {}) if newer("reports/mbv3_health.json", "models/net_mbv3.tflite") else {}
gate("mbv3_non_degenerate", mh.get("passes") is True and mh.get("images", 0) >= 100
     and mh.get("distinct_logit_fraction", 0) >= 0.9 and mh.get("min_distinct_int8_per_tensor", 0) >= 32,
     distinct_logit_fraction=mh.get("distinct_logit_fraction"), min_distinct=mh.get("min_distinct_int8_per_tensor"))
mo = (load("reports/mbv3_ops.json") or {}) if newer("reports/mbv3_ops.json", "models/net_mbv3.tflite") else {}
gate("mbv3_new_ops_exact_1000_cases", mo.get("all_exact") is True and all(
     v["cases"] >= 1000 and v["mismatches"] == 0 for v in mo.get("results", {}).values()) and len(mo.get("results", {})) == 3,
     **{k: dict(cases=v["cases"], mismatches=v["mismatches"]) for k, v in mo.get("results", {}).items()})
ls_ = load("reports/lut_ops_stretch.json") or {}
gate("stretch_logistic_tanh_tables", ls_.get("all_exact") is True and all(
     v["cases"] >= 1000 and v["mismatches"] == 0 for v in ls_.get("results", {}).values()) and len(ls_.get("results", {})) == 2,
     **{k: dict(cases=v["cases"], elements=v["elements"], mismatches=v["mismatches"]) for k, v in ls_.get("results", {}).items()})
tc3 = load(f"build/prog_mbv3{SFX}/tiled_check.json") or {}
gate("tiled_exec_eq_intref_mbv3", tc3.get("n_images") == 200 and tc3.get("tiled_mismatch") == 0
     and tc3.get("lazy_mismatch") == 0 and tc3.get("intref_vs_ref_logit_mismatch") == 0, **tc3)
em3 = mb_entry(f"build/prog_m{SFX}_rtl_result.json", "mbv3")
mm3 = load(f"build/prog_mbv3{SFX}/meta.json") or {}
gate("mbv3_rtl_eq_intref_all_tensors", mb_ok(em3, 200) and em3["readback_tensors"] >= 50 * len(mm3.get("tensors", [1])),
     **(em3 or {}))
rr3 = mb_ref(f"prog_mbv3{SFX}", 200)
gate("mbv3_rtl_eq_tflite_ref", rr3 and rr3["logit_mismatch"] == 0 and rr3["class_mismatch"] == 0, **(rr3 or {}))
seeds3 = [mb_entry(f"build/mbv3_rnd_seed{s}{SFX}.json", "mbv3") for s in (21, 22, 23, 24, 25)]
gate("mbv3_random_dram_backpressure_5_seeds", all(mb_ok(e, 20, perf=False) for e in seeds3),
     images=[e and e["images"] for e in seeds3], tensors=sum(e["tensors"] for e in seeds3 if e))
pf3 = load("reports/mbv3_perf.json")
if pf3:
    info["mbv3_perf"] = {k: v for k, v in pf3.items() if k not in ("sweep", "by_kind")}
pf = load("reports/mbv2_perf.json")
if pf:
    info["mbv2_perf"] = {k: v for k, v in pf.items() if k not in ("sweep", "by_kind")}

# 3-v1.4: Net-M / Net-W stay cycle-identical (B), Net-DS depthwise utilization (measured PERF_LAYER)
if VARIANT == "B":
    em, ew, eds, emw = rtl_entry("m"), rtl_entry("w"), rtl_entry("ds"), rtl_entry("mw")
    gate("netm_netw_cycles_unchanged", em and ew and em["perf_total"] == 10879 and ew["perf_total"] == 8039
         and eds and eds["perf_total"] == 12111 and emw and emw["perf_total"] == 27846,
         netm=em and em["perf_total"], netw=ew and ew["perf_total"], netds=eds and eds["perf_total"],
         netm_wide=emw and emw["perf_total"])
ed, md = rtl_entry("ds"), load(f"build/prog_ds{SFX}/meta.json")
if ed and md:
    for li, L in enumerate(md["layers"]):
        if L["op"] == "DW":
            useful = L["Ho"] * L["Wo"] * L["Cout"] * 9
            info[f"netds_dw_layer{li}"] = dict(cycles=ed["perf_layer"][li], useful_macs=useful,
                                               utilization=useful / (64.0 * ed["perf_layer"][li]))
    info["netds_perf_layer"] = ed["perf_layer"]

# 3a. stretch: third program (Net-M-wide 16-32-32) RTL vs TFLite REF directly
e = rtl_entry("mw")
ref_p = os.path.join(B, "golden", "net_mw_ref.npy")
out_p = os.path.join(B, f"prog_mw{SFX}_rtl_out.bin")
if e and os.path.exists(ref_p) and os.path.exists(out_p):
    ref = np.load(ref_p)
    out = np.fromfile(out_p, np.int8).reshape(ref.shape[0], -1).astype(np.int64)
    bad = int(np.count_nonzero(out[:, 1:] != ref)) + int(np.count_nonzero(out[:, 0] != ref.argmax(1)))
    gate("stretch_netm_wide_rtl_eq_tflite_ref", bad == 0 and e["perf_mismatch"] == 0 and e["readback_mismatch"] == 0,
         images=e["images"], mismatches=bad, cycles=e["perf_total"], perf_layer=e["perf_layer"])
else:
    gate("stretch_netm_wide_rtl_eq_tflite_ref", False, reason="missing")

# 3b. random-architecture model zoo (RTL vs REF directly)
z = load("reports/model_zoo.json")
gate("model_zoo_rtl_eq_tflite_ref", z and z["all_pass"] and len(z["models"]) >= 20 and z.get("variant") == VARIANT,
     models=z and len(z["models"]), refused=z and len(z["refused"]),
     logits=z and sum(m["logits"] for m in z["models"]))

# 3c. extra back-pressure seeds (seed 2: 60% gaps/stalls; seed 3: long result-stall bursts) and RTL provenance
for sd in (2, 3):
    j = load(f"build/bp_seed{sd}{SFX}.json") or {}
    ents = [j.get(k) for k in ("prog", "prog2", "prog3", "prog4") if isinstance(j.get(k), dict)]
    gate(f"backpressure_seed{sd}", len(ents) == 4 and j.get("pass") is True and j.get("rtl_variant") == VARIANT
         and all(e["class_mismatch"] == 0 and e["logit_mismatch"] == 0 and e["perf_mismatch"] == 0 and e["images"] > 0
                 for e in ents), images=[e["images"] for e in ents])
mj = load(f"build/prog_m{SFX}_rtl_result.json") or {}
gate("rtl_result_provenance", mj.get("rtl_variant") == VARIANT, rtl_variant=mj.get("rtl_variant"))

# 4. one-shot random single-layer tests
o = load(f"build/oneshot{SFX}_rtl_result.json")
oo = (o or {}).get("oneshot", {})
gate("oneshot_random_layers", oo.get("tests", 0) >= 200 and oo.get("data_fail", 1) == 0 and oo.get("perf_fail", 1) == 0
     and oo.get("invalid_skipped", 1) == 0, **oo)
# stretch 1: conv1 tap packing (packed one-shot layers + streamed packed frames incl. framing errors)
pk = (o or {}).get("packed_tap_tests", {})
pm = load(f"build/prog_m{SFX}/meta.json") or {}
pkl = [s for s in (load(f"build/oneshot{SFX}/index.json") or []) if s.get("op") == "CONV_PACKED"]
gate("stretch_conv1_tap_packing", pk.get("cases", 0) >= 50 and pk.get("failures", 1) == 0 and len(pkl) >= 20
     and bool(pm.get("layers")) and pm["layers"][0].get("packed") == 1, regtest_cases=pk.get("cases"),
     regtest_failures=pk.get("failures"), oneshot_packed_layers=len(pkl),
     netm_conv1_model_cycles=(pm.get("layers") or [{}])[0].get("cycles", {}).get("total"))
# v1.4: >= 40 one-shot layers each of DEPTHWISE, 1x1 CONV and ADD through the real sequencer (same run)
idx = load(f"build/oneshot{SFX}/index.json") or []
cnt = {op: sum(1 for t in idx if t.get("op") == op) for op in ("DW", "PW", "ADD")}
gate("oneshot_dw_pw_add", all(v >= 40 for v in cnt.values()) and oo.get("data_fail", 1) == 0
     and oo.get("perf_fail", 1) == 0 and oo.get("tests", 0) == len(idx), **cnt,
     offsets=sum(1 for t in idx if t.get("src_off") or t.get("dst_off")),
     same_bank=sum(1 for t in idx if t.get("same_bank")))
# v2.0: >= 30 random one-shot tests of every new layer type (expected values from golden/int_ref.py per-op functions)
vo = (load(f"build/vit_oneshot{SFX}_rtl_result.json") or {}).get("vit_oneshot", {})
vk = vo.get("per_kind", {})
gate("oneshot_vit_ops", all(vk.get(k, 0) >= 30 for k in ("LUT", "ADD", "SUB", "MUL", "MEAN", "SMAX", "MM", "PWS"))
     and vo.get("data_fail", 1) == 0 and vo.get("perf_fail", 1) == 0 and vo.get("perf_model_missing", 1) == 0, **vo)
ob = (load(f"build/oneshot_big{SFX}_rtl_result.json") or {}).get("oneshot", {})
gate("oneshot_large_layers", ob.get("tests", 0) > 0 and ob.get("data_fail", 1) == 0 and ob.get("perf_fail", 1) == 0, **ob)

# 5. cocotb unit tests
ul = os.path.join(B, "unit.log")
txt = open(ul).read() if os.path.exists(ul) else ""
m = re.search(r"(\d+) passed", txt)
gate("cocotb_unit", m is not None and "failed" not in txt and int(m.group(1)) >= 3, passed=int(m.group(1)) if m else 0)

# 6. lint / synth / coverage
gate("verilator_lint", os.path.exists(os.path.join(B, "lint.ok")))
su = open(os.path.join(R, f"synth_util{SFX}.txt")).read() if os.path.exists(os.path.join(R, f"synth_util{SFX}.txt")) else ""
def num(k):  # noqa: E302
    mm = re.search(rf"{k}\s+(\d+)", su)
    return int(mm.group(1)) if mm else None
mult, dp = num("MULT18X18D"), num("DP16KD")
gate("yosys_check_no_latches", num("latches") == 0 and num("check problems") == 0, latches=num("latches"))
# v1.4: + 16 MULT18X18D for the ADD unit (8 lanes x 10x31 multiply) -> upper bound 110 -> 120
# v2.0: + 18 MULT18X18D (MUL lanes, reciprocal, softmax output, WCOPY bias) -> <= 156 (LFE5U-85F);
#       + 63 DP16KD (WSRAM 8192, PSRAM 2048, DESC 2 x 128 x 128, LUT 8 x 4096 x 8, EXP 8 x 1024 x 32) -> <= 208
# v2.2: LUT 8 x 8192 x 8 (32 slots, + 16 DP16KD) -> 137 measured
gate("resource_ranges", mult is not None and 64 <= mult <= 156 and dp is not None and 30 <= dp <= 208,
     MULT18X18D=mult, DP16KD=dp, LUT4=num("LUT4"), FF=num("TRELLIS_FF"))
cv = open(os.path.join(R, f"coverage{SFX}", "summary.txt")).read() if os.path.exists(os.path.join(R, f"coverage{SFX}", "summary.txt")) else ""
mm = re.search(r"TOTAL\s+(\d+)/\s*(\d+)\s+([\d.]+)%", cv)
gate("line_coverage_95", mm is not None and float(mm.group(3)) >= 95.0, percent=float(mm.group(3)) if mm else None)

# 7. P&R
p = load("reports/pnr/pnr.json")
gate("pnr_50MHz_3_seeds", p and p["gate_pass"] and len(p["seeds"]) >= 3 and p.get("variant") == VARIANT,
     fmax_gate_median=p and p["fmax_gate_median"], fmax_target_max=p and p["fmax_target_max"],
     fmax_target_median=p and p["fmax_target_median"])
bt = open(os.path.join(R, "pnr", "bitstream.txt")).read() if os.path.exists(os.path.join(R, "pnr", "bitstream.txt")) else ""
gate("ecppack_bitstream", os.path.exists(os.path.join(B, "pnr", "npu.bit")) and bt.startswith(f"variant {VARIANT} ")
     and p is not None and p["gate_pass"], bitstream=bt.strip())
gate("formal_sby", os.path.exists(os.path.join(B, "formal.ok")),
     results=open(os.path.join(R, "formal.txt")).read().strip().splitlines() if os.path.exists(os.path.join(R, "formal.txt")) else None)
mal = os.path.join(B, "make_all.log")
if os.path.exists(mal) and os.environ.get("IN_MAKE_ALL"):
    steps = [ln.split() for ln in open(mal) if ln.strip()]
    gate("make_all_steps", steps and all(st[1] == "pass" for st in steps), steps=[" ".join(st) for st in steps])
ra = open(os.path.join(B, "regress_a.log")).read() if os.path.exists(os.path.join(B, "regress_a.log")) else ""
ra_runs = [ln for ln in ra.splitlines() if ln.startswith(("PROG ", "MBV2 ", "MBV3 "))]
ra_mb = [ln for ln in ra_runs if ln.startswith(("MBV2 ", "MBV3 "))]
gate("variant_a_regression", "RESULT PASS" in ra and "FAIL" not in ra
     and all("class_mm=0 logit_mm=0" in ln for ln in ra_runs)
     and len(ra_mb) == 2 and all("tensor_hash_mm=0" in ln and "readback_mm=0" in ln and " perf_mm=0" in ln for ln in ra_mb)
     and "readback_layers=300 readback_mm=0" in ra and "readback_layers=200 readback_mm=0" in ra
     and any(int(t) >= 240 for t in re.findall(r"ONESHOT tests=(\d+) data_fail=0 perf_fail=0 ", ra)))
gate("xc7z020_estimate", os.path.exists(os.path.join(R, "xc7z020_estimate.md")))

allok = all(g["pass_"] for g in gates.values())
out = dict(delivered_variant=VARIANT, all_pass=allok, gates={k: {("pass" if kk == "pass_" else kk): vv for kk, vv in v.items()} for k, v in gates.items()},
           info=info)
os.makedirs(R, exist_ok=True)
json.dump(out, open(os.path.join(R, "summary.json"), "w"), indent=1, default=str)
for k, v in gates.items():
    print(f"{'PASS' if v['pass_'] else 'FAIL'}  {k}")
print("ALL PASS" if allok else "SOME GATES FAILED")
sys.exit(0 if allok else 1)
