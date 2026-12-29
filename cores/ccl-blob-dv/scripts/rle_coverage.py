"""Coverage summary for the NEW modules of the 2 px/clk run-length variant (rtl/rle/: line / toggle per file, SVA
cover properties of tb/sva/rle_sva.sv). Derived from code_coverage_rc.py. Usage: rle_coverage.py merged.dat
-> reports/rle/coverage.json + .md ; exit 1 unless line >= 98 % and every rle cover is hit; toggle is reported
against its 90 % target (not gating). Reused v1 modules (eof_scanner, sdp_ram, axil_regs, ...) are covered by the
v1 report."""
import collections, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from code_coverage import parse  # noqa: E402

NEW = {"rle_guard.sv", "rle_runs.sv", "cca_rle_core.sv", "rle_top.sv"}

# Waived line points: (file, exact stripped source text of the line). Only the two area == 0 branches of ft_merge
# (inherited from cca_core): both call sites (S_UN4: two FT roots; S_FL3: an FT root and the current run) always
# pass live feature words with area >= 1, which tb/sva/rle_sva.sv a_merge_nz_un / a_merge_nz_fl assert in every
# SVA simulation. The raw line percentage (no waiver) is always reported next to the waived one.
WAIVED = {("cca_rle_core.sv", "if (a[O_AREA +: AB] == '0)"),
          ("cca_rle_core.sv", "else if (b[O_AREA +: AB] == '0)")}
RTL_DIR = os.path.join(ROOT, "rtl", "rle")


def src_line(f, l):
    try:
        return open(os.path.join(RTL_DIR, f)).read().splitlines()[int(l) - 1].strip()
    except (OSError, ValueError, IndexError):
        return None


def main():
    pts = parse(sys.argv[1])
    # a module can be instantiated in several builds / hierarchies (product top, undersized top, iCE40 core):
    # a point is identified by (file, type, line, column/comment) and counts as hit if any instance hit it
    pts_by_key = {}
    covers = {}
    for p in pts:
        f = os.path.basename(p.get("f", "?"))
        typ = p.get("page", "").split("/")[0].replace("v_", "")
        if typ == "user":
            if f == "rle_sva.sv":
                k = p.get("o", "?")
                covers[k] = covers.get(k, 0) + p["count"]
            continue
        if f not in NEW:
            continue
        typ = "toggle" if typ == "toggle" else "line"
        key = (f, typ, p.get("l", "?"), p.get("n", ""), p.get("o", ""))
        pts_by_key[key] = pts_by_key.get(key, 0) + p["count"]
    agg = collections.defaultdict(lambda: [0, 0])
    tot = collections.defaultdict(lambda: [0, 0])
    missed = collections.defaultdict(list)
    for (f, typ, l, n, o), c in sorted(pts_by_key.items()):
        agg[(f, typ)][1] += 1
        tot[typ][1] += 1
        if c > 0:
            agg[(f, typ)][0] += 1
            tot[typ][0] += 1
        else:
            missed[(f, typ)].append(f"{l}:{o}")
    pct = lambda v: round(100.0 * v[0] / max(1, v[1]), 2)  # noqa: E731
    waived = sorted(f"{f}:{l}:{o}" for (f, typ, l, n, o), c in pts_by_key.items()
                    if typ == "line" and c == 0 and (f, src_line(f, l)) in WAIVED)
    line_waived = [tot["line"][0], tot["line"][1] - len(waived)]
    # informational breakdown (NOT used for the pass criterion): unhit toggle bits of status counters / config
    # registers whose width exceeds any value a simulation can reach (e.g. bit 31 of a 32-bit stall counter)
    import re as _re
    wide = {"blob_cnt", "alloc_cnt", "stall_cnt", "st_blob_count", "st_allocs", "st_stall_cycles", "st_blobs",
            "st_stall", "mon_stall", "r_blob", "r_allocs", "r_stall", "st_box_drop", "st_late", "st_markers", "st_ferr",
            "st_drop", "st_skip", "fed", "markers_drawn", "discard_to", "cfg_w", "cfg_h", "mon_line_stall_max", "lmax",
            "lstall", "st_peak_live", "st_peak"}
    wide_missed = sum(1 for (f, typ, l, n, o), c in pts_by_key.items()
                      if typ == "toggle" and c == 0 and _re.sub(r"\[\d+\]$", "", o) in wide)
    out = dict(gate="line (after the documented waiver of unreachable points) >= 98 % and every rle cover hit "
                    "(raw line % reported; toggle target 90 % reported, not gating)",
               line_raw_pct=pct(tot["line"]), line_waived_points=waived,
               line_pct_after_waiver=pct(line_waived), line_raw_target_met=pct(tot["line"]) >= 98.0,
               toggle_target_met=pct(tot["toggle"]) >= 90.0,
               total={t: dict(hit=v[0], points=v[1], pct=pct(v)) for t, v in tot.items()},
               per_file={f"{f}:{t}": dict(hit=v[0], points=v[1], pct=pct(v)) for (f, t), v in sorted(agg.items())},
               covers=covers, covers_unhit=sorted(k for k, c in covers.items() if c == 0),
               missed={f"{f}:{t}": v[:60] for (f, t), v in missed.items()},
               toggle_missed_in_wide_counters=wide_missed,
               toggle_pct_excluding_wide_counter_bits=round(100.0 * tot["toggle"][0] / max(1, tot["toggle"][1] - wide_missed), 2))
    out["merged_file"] = sys.argv[1]
    od = os.path.join(ROOT, "reports", "rle")
    os.makedirs(od, exist_ok=True)
    json.dump(out, open(os.path.join(od, "coverage.json"), "w"), indent=1)
    with open(os.path.join(od, "coverage.md"), "w") as fh:
        fh.write("# Code coverage of the run-length modules (rtl/rle/; Verilator, SVA on)\n\n"
                 "| file | line hit/points | line % | toggle hit/points | toggle % |\n|---|---|---|---|---|\n")
        for f in sorted({k[0] for k in agg}):
            l = agg.get((f, "line"), [0, 0]); t = agg.get((f, "toggle"), [0, 0])
            fh.write(f"| {f} | {l[0]}/{l[1]} | {pct(l)} | {t[0]}/{t[1]} | {pct(t)} |\n")
        l, t = tot["line"], tot["toggle"]
        fh.write(f"| **total** | {l[0]}/{l[1]} | **{pct(l)}** | {t[0]}/{t[1]} | **{pct(t)}** |\n\n")
        fh.write(f"Line coverage raw **{pct(l)} %** (target 98 %: {'met' if pct(l) >= 98 else 'NOT met raw'}); "
                 f"waived as unreachable: {waived or 'none'} (the area == 0 branches of ft_merge; both call sites pass "
                 f"live feature words, asserted by a_merge_nz_un / a_merge_nz_fl in every SVA run); after the waiver "
                 f"**{out['line_pct_after_waiver']} %**.\n\n")
        fh.write(f"Pass criterion: line after the waiver >= 98 % and every rle cover hit. Toggle target 90 %: "
                 f"{'met' if pct(t) >= 90 else 'NOT MET'} (reported, not gating). Of the {t[1] - t[0]} unhit toggle points, "
                 f"{out['toggle_missed_in_wide_counters']} are bits of status counters / config registers above the "
                 f"range the runs can reach (32-bit stall counter, 16-bit status / config fields); excluding them toggle would be {out['toggle_pct_excluding_wide_counter_bits']} % "
                 f"(informational only, not the criterion).\n\n")
        fh.write("## SVA cover properties (tb/sva/rle_sva.sv)\n\n| cover | hits |\n|---|---|\n")
        for k, c in sorted(covers.items()):
            fh.write(f"| {k} | {c} |\n")
        fh.write(f"\nUnhit covers: {out['covers_unhit'] or 'none'}\n\n## Missed points\n")
        for k, v in sorted(missed.items()):
            fh.write(f"\n**{k[0]} {k[1]}**: " + ", ".join(v[:60]) + "\n")
    print(json.dumps(out["total"]), "unhit covers:", out["covers_unhit"])
    ok = out["line_pct_after_waiver"] >= 98.0 and not out["covers_unhit"]
    tg = out["total"]["toggle"]["pct"]
    print(f"line raw {out['total']['line']['pct']} %, after waiver of {len(waived)} unreachable points "
          f"{out['line_pct_after_waiver']} % (gate >= 98 %), unhit covers {len(out['covers_unhit'])} (gate 0): "
          f"{'PASS' if ok else 'FAIL'}; toggle {tg} % vs target 90 %: {'met' if tg >= 90 else 'NOT MET (reported, not gating)'}")
    print("toggle missed in over-wide counters:", out["toggle_missed_in_wide_counters"],
          "-> toggle excluding them", out["toggle_pct_excluding_wide_counter_bits"], "% (informational)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
