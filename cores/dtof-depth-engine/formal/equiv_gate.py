"""Gate-side netlist for the yosys equivalence checks (formal/run_equiv_*.py).

Since stretch 3 (BPC_P / TOP2_P, spec §1), dtof_top instantiates hist_unit / peak_unit inside the
generate blocks g_hist1 / g_peak1 (the default path; hist_unit4 / peak_unit4 in g_hist4 / g_peak4 otherwise),
so their flattened net names gain a block prefix (`\\g_hist1.u_hist.pend` instead of `\\u_hist.pend`).
`equiv_make` pairs gold and gate state by net name, so the gate is first flattened in its own yosys run,
written as RTLIL, and the two prefixes are renamed back to the pre-stretch-3 instance names. The renaming
changes labels only (no cell, connection or width): an inequivalence still fails the proof.
"""
import subprocess
from pathlib import Path

RENAME = (("g_hist1.u_hist", "u_hist"), ("g_peak1.u_peak", "u_peak"))


def write_gate(srcs, chparam, out_il: Path, log: Path, timeout=3600):
    """Flatten dtof_top from srcs with `chparam` (e.g. '-set LOG2B_P 4 -set COATES_P 0'), memories mapped,
    renamed to `gate`; write RTLIL with the generate-block prefixes removed. Returns the yosys rc."""
    out_il.parent.mkdir(parents=True, exist_ok=True)
    raw = out_il.with_suffix(".raw.il")
    script = "; ".join([
        "read_verilog -sv " + " ".join(str(s) for s in srcs),
        f"chparam {chparam} dtof_top",
        "prep -flatten -top dtof_top", "memory_map", "opt -fast",
        "rename dtof_top gate", f"write_rtlil {raw}",
    ])
    p = subprocess.run(["yosys", "-q", "-l", str(log), "-p", script], capture_output=True, text=True,
                       timeout=timeout)
    if p.returncode:
        return p.returncode
    txt = raw.read_text()
    for a, b in RENAME:
        txt = txt.replace(a, b)
    out_il.write_text(txt)
    raw.unlink()
    return 0
