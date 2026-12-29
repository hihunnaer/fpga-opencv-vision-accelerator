#!/usr/bin/env python3
"""mutation/equivalence.json: manual survivor verdicts keyed by the mutate line without -src/-wire/-wirebit
({"mutate -mode ...": {"equivalent": "yes"|"no", "note": "..."}}); build/mutation/m<id>/equiv.json: miter result.

Builds reports/kill_matrix.csv, reports/kill_matrix.png and reports/mutation.md from
build/mutation/m<id>/{result,formal,pyuvm}.json and mutation/equivalence.json (survivor analysis).

Usage: report.py
"""
import csv, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_mutants as G  # noqa: E402

ROOT, BUILD = G.ROOT, G.BUILD
REP = os.path.join(ROOT, "reports")
METHODS = ["directed", "exhaustive4x4", "vl_random", "sva", "pyuvm", "formal"]
KILL = ("killed", "killed-timeout")


def load():
    muts = G.read_list()
    eq = json.load(open(os.path.join(ROOT, "mutation", "equivalence.json"))) \
        if os.path.exists(os.path.join(ROOT, "mutation", "equivalence.json")) else {}
    rows = []
    for i, line in enumerate(muts, 1):
        p = os.path.join(BUILD, f"m{i}", "result.json")
        if not os.path.exists(p):
            continue
        r = json.load(open(p))
        cols = dict(r.get("columns", {}))
        if not r.get("build_ok"):
            cols = {m: "build-fail" for m in METHODS[:4]}
        survived4 = all(cols.get(m) not in KILL for m in METHODS[:4])
        # second-stage columns: only for survivors of the 4 mandatory columns
        for m in ("pyuvm", "formal"):
            fp = os.path.join(BUILD, f"m{i}", f"{m}.json")
            if not survived4:
                cols[m] = "not-run"           # not needed (already killed)
            elif os.path.exists(fp):
                cols[m] = json.load(open(fp)).get("column", "not-run")
            else:
                cols[m] = "not-run"
        killers = [m for m in METHODS if cols.get(m) in KILL]
        key = re.sub(r" -(src|wire|wirebit) \S+", "", line)
        e = dict(eq.get(key, {}))
        ep = os.path.join(BUILD, f"m{i}", "equiv.json")
        auto = json.load(open(ep)) if os.path.exists(ep) else {}
        if auto:
            e["auto"] = auto.get("verdict", "")
            if auto.get("verdict", "").startswith("equivalent (proved") and "equivalent" not in e:
                e["equivalent"] = "yes"
            if auto.get("verdict", "").startswith("NOT equivalent"):
                if e.get("equivalent") == "yes":
                    e["equivalent"] = "CONFLICT"   # manual argument contradicted by a miter counterexample
                e.setdefault("equivalent", "no")
            e["note"] = (e.get("note", "") + f" [miter: {e['auto']}]").strip()
        rows.append({
            "id": i, "module": G.field(line, "module"), "mode": G.field(line, "mode"),
            "cell": G.field(line, "cell"), "port": f"{G.field(line, 'port')}[{G.field(line, 'portbit')}]"
            + (f" ctrl[{G.field(line, 'ctrlbit')}]" if G.field(line, "ctrlbit") else ""),
            "src": G.src_of(line), "cols": cols, "killers": killers,
            "first": killers[0] if killers else "", "equivalent": e.get("equivalent", "") if not killers else "",
            "eq_note": e.get("note", "") if not killers else "", "asserts": r.get("sva_asserts", []),
            "sva_scoreboard": r.get("sva_scoreboard", False),
            "stall_only": r.get("runs", {}).get("directed", {}).get("stall_only", False),
            "runs": {k: v["status"] for k, v in r.get("runs", {}).items()},
        })
    return rows


def write_csv(rows):
    with open(os.path.join(REP, "kill_matrix.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["mutant", "module", "mode", "cell", "port_bit", "src"] + METHODS +
                   ["first_killer", "n_killers", "sva_assertions", "sva_build_scoreboard_mismatch",
                    "directed_stall_only", "equivalent", "note"])
        for r in rows:
            w.writerow([r["id"], r["module"], r["mode"], r["cell"], r["port"], r["src"]] +
                       [r["cols"].get(m, "not-run") for m in METHODS] +
                       [r["first"] or "none", len(r["killers"]), " ".join(r["asserts"]),
                        int(r["sva_scoreboard"]), int(r["stall_only"]), r["equivalent"], r["eq_note"]])


def plot(rows):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    code = {"killed": 0, "killed-timeout": 1, "survived": 2, "not-run": 3, "inconclusive": 3, "build-fail": 3}
    colors = ["#1757ac", "#84b9f3", "#f47230", "#ffffff"]
    n = len(rows)
    fig, ax = plt.subplots(figsize=(7.2, max(6, 0.17 * n + 1.6)))
    for y, r in enumerate(rows):
        for x, m in enumerate(METHODS):
            v = r["cols"].get(m, "not-run")
            c = code.get(v, 3)
            ax.add_patch(plt.Rectangle((x + 0.04, y + 0.06), 0.92, 0.88, facecolor=colors[c],
                                       edgecolor="#c2c2c2" if c == 3 else "none", lw=0.6,
                                       hatch="////" if c == 3 else None))
    ax.set_xlim(0, len(METHODS)); ax.set_ylim(n, 0)
    ax.set_xticks([i + 0.5 for i in range(len(METHODS))]); ax.set_xticklabels(METHODS, fontsize=8, color="#191919")
    ax.xaxis.tick_top()
    labels, lcol = [], []
    for r in rows:
        only = r["killers"][0] if len(r["killers"]) == 1 else ""
        tag = {"exhaustive4x4": "  ONLY exh", "sva": "  ONLY SVA", "formal": "  ONLY formal",
               "directed": "  ONLY directed"}.get(only, "")
        if not r["killers"]:
            tag = "  EQUIV" if r["equivalent"] == "yes" else "  SURVIVOR"
        labels.append(f"m{r['id']} {'core' if r['module'] == 'cca_core' else 'scan'} {r['mode']}{tag}")
        lcol.append({"  ONLY exh": "#6a4ce2", "  ONLY SVA": "#008a17", "  ONLY formal": "#ec4647",
                     "  SURVIVOR": "#dc3c3d", "  EQUIV": "#666666", "  ONLY directed": "#1757ac"}.get(tag, "#666666"))
    ax.set_yticks([i + 0.5 for i in range(n)]); ax.set_yticklabels(labels, fontsize=6.5)
    for t, c in zip(ax.get_yticklabels(), lcol):
        t.set_color(c)
        if c != "#666666":
            t.set_fontweight("bold")
    for s in ax.spines.values():
        s.set_visible(False)
    ax.tick_params(length=0)
    leg = [Patch(facecolor=colors[0], label="killed"), Patch(facecolor=colors[1], label="killed (timeout/watchdog)"),
           Patch(facecolor=colors[2], label="survived"),
           Patch(facecolor="#ffffff", edgecolor="#c2c2c2", hatch="////", label="not run")]
    ax.legend(handles=leg, loc="upper center", bbox_to_anchor=(0.5, -0.005), ncol=4, fontsize=7, frameon=False)
    ax.set_title("cca_core / eof_scanner mutants x verification methods\n"
                 "row labels: purple = killed ONLY by exhaustive, green = ONLY by SVA, red = ONLY by formal or\n"
                 "non-equivalent survivor, blue = ONLY by directed (STALL_CYCLES); pyuvm/formal run on survivors only",
                 fontsize=8, color="#191919", pad=22)
    fig.tight_layout()
    fig.savefig(os.path.join(REP, "kill_matrix.png"), dpi=150, facecolor="#ffffff")


def md(rows):
    n = len(rows)
    killed = [r for r in rows if r["killers"]]
    surv = [r for r in rows if not r["killers"]]
    equiv = [r for r in surv if r["equivalent"] == "yes"]
    noneq = n - len(equiv)
    score = 100.0 * len(killed) / noneq if noneq else 100.0
    per = {m: sum(1 for r in rows if r["cols"].get(m) in KILL) for m in METHODS}
    per_t = {m: sum(1 for r in rows if r["cols"].get(m) == "killed-timeout") for m in METHODS}
    uniq = {m: [r["id"] for r in rows if r["killers"] == [m]] for m in METHODS}
    ran = {m: sum(1 for r in rows if r["cols"].get(m) not in ("not-run", "build-fail")) for m in METHODS}
    first = {m: sum(1 for r in rows if r["first"] == m) for m in METHODS}
    mods = {}
    for r in rows:
        k = (r["module"], r["mode"])
        a = mods.setdefault(k, [0, 0, 0])
        a[0] += 1; a[1] += bool(r["killers"]); a[2] += (r["equivalent"] == "yes")
    L = []
    L.append("# Mutation campaign: cca_core + eof_scanner\n")
    L.append("Generated by `mutation/report.py` from `build/mutation/` (see `mutation/README.md`).\n")
    L.append("**Scope:** only `cca_core` and `eof_scanner` are mutated (Yosys `mutate` restricted to those two "
             "modules; `sdp_ram` excluded). The front end (`frame_guard`, `morph_open3`), `axil_regs`, "
             "`record_fifo`, `axis_skid` and `ccl_top` are NOT mutated, so this score says nothing about their "
             "verification.\n")
    meta_p = os.path.join(BUILD, "campaign_meta.json")
    if os.path.exists(meta_p):
        mt = json.load(open(meta_p))
        tot = sum(json.load(open(p)).get("secs", 0) + json.load(open(p)).get("sva_secs", 0)
                  for p in [os.path.join(BUILD, f"m{r['id']}", "result.json") for r in rows]
                  + [os.path.join(BUILD, "m0", "result.json")] if os.path.exists(p))
        jobs = mt.get("jobs") or 3
        L.append(f"Campaign: rtl hash `{mt.get('rtl_hash')}`, SVA hash `{mt.get('sva_hash')}` (tb/sva/ccl_sva.sv "
                 f"used verbatim), {jobs} parallel jobs. Simulation columns: {tot / 60:.0f} min of per-mutant "
                 f"wall time (~{tot / 60 / jobs:.0f} min elapsed at {jobs} jobs; 3 Verilator builds + 7 runs per "
                 f"mutant); pyuvm column: {mt.get('pyuvm_s', 0) / 60:.0f} min; formal: "
                 f"{mt.get('formal', 'see formal_s')}. Last `--all` invocation: {mt.get('total_s')} s "
                 f"({'regenerated all mutants' if mt.get('regenerated') else 'resumed earlier per-mutant results'})."
                 "\n")
    L.append(f"* Mutants: **{n}** (Yosys 0.33 `mutate`, netlist at MAX_W=64 / MAX_LABELS=256), "
             f"mutant 0 (unmutated netlist) passes every method.")
    L.append(f"* Killed: **{len(killed)}**, survived: {len(surv)} of which equivalent: **{len(equiv)}**")
    L.append(f"* Mutation score (killed / non-equivalent): **{len(killed)}/{noneq} = {score:.1f}%** "
             f"(gate >= 95%: **{'PASS' if score >= 95 else 'FAIL'}**)\n")
    L.append("| method | runs on | killed | of which timeout/watchdog | first killer | unique kills |")
    L.append("|---|---|---|---|---|---|")
    for m in METHODS:
        L.append(f"| {m} | {ran[m]} | {per[m]} | {per_t[m]} | {first[m]} | {len(uniq[m])}"
                 f"{' (' + ', '.join('m%d' % i for i in uniq[m]) + ')' if uniq[m] else ''} |")
    L.append("\nFirst killer = first method in the order above (cheapest first). pyuvm/formal run only on survivors of "
             "the first four columns.\n")
    L.append("| module | mode | mutants | killed | equivalent |")
    L.append("|---|---|---|---|---|")
    for (mo, md_), a in sorted(mods.items()):
        L.append(f"| {mo} | {md_} | {a[0]} | {a[1]} | {a[2]} |")
    return L, surv


def main():
    rows = load()
    os.makedirs(REP, exist_ok=True)
    write_csv(rows)
    plot(rows)
    L, surv = md(rows)
    extra = os.path.join(ROOT, "mutation", "mutation_notes.md")
    if os.path.exists(extra):
        L.append("")
        L.append(open(extra).read())
    open(os.path.join(REP, "mutation.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L[:20]))


if __name__ == "__main__":
    main()
