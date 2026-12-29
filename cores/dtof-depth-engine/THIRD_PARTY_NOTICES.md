# Third-party notices

This repository contains **no vendored third-party source code, data sets, model weights or fonts**. Every
source file (RTL, testbenches, golden model, simulator, scripts, formal harnesses, Vivado/HLS scripts) was
written for this project. The `formal/ref_pre_*/` directories are earlier snapshots of this project's own RTL,
kept as references for the equivalence proofs.

## Tools and packages fetched or required at build time (not committed)

| Component | How it is obtained | License (upstream) |
|---|---|---|
| SymbiYosys (`sby`) | `make` clones https://github.com/YosysHQ/sby (branch `yosys-0.33`) into `tools/src/sby` and installs it into `tools/sby` (both git-ignored) | ISC |
| Yosys 0.33 | system install | ISC |
| Icarus Verilog 12.0 | system install | GPL-2.0-or-later |
| Verilator 5.020 | system install | LGPL-3.0-only or Artistic-2.0 |
| nextpnr-ecp5 / nextpnr-ice40 0.6 | system install | ISC |
| Project Trellis (ecppack, ECP5 database) | system install | ISC (tools); see upstream for the database |
| Project IceStorm (icepack, iCE40 database) | system install | ISC |
| Z3 4.8.12 | system install | MIT |
| numpy | `make venv` (pip, `.venv/`, git-ignored) | BSD-3-Clause (the wheel also bundles 0BSD, MIT, Zlib, CC0-1.0 parts) |
| scipy | `make venv` | BSD-3-Clause (the wheel bundles further permissively licensed libraries) |
| matplotlib | `make venv` | Matplotlib License (PSF-based) |
| PyYAML | `make venv` | MIT |
| imageio | `make venv` | BSD-2-Clause |
| cocotb 2.1.0 | `make venv` | BSD-3-Clause |
| cocotb-test | `make venv` | BSD (package metadata does not name the variant) |
| transitive pip dependencies (e.g. Pillow, contourpy, kiwisolver) | installed by pip with the packages above | see each package's metadata |
| Vivado / Vitis HLS (AMD/Xilinx) | not used; the scripts in `vivado/` are NOT RUN | proprietary (not redistributed) |

None of these are redistributed here. Package versions are not pinned (except cocotb), so the licenses above were
read from the versions installed in the verification run; check each upstream project for its exact, current
license text.

## Committed files produced by third-party tools

These files are outputs of the tools above, run on this project's sources. They are kept because the README
cites them as evidence. They contain tool banners (for example the Yosys copyright line, which includes the
Yosys author's public contact address) but no third-party source code.

| Files | Produced by |
|---|---|
| `reports/pnr_logs/*.log`, `reports/pnr_logs/*.stdout` | Yosys, nextpnr, ecppack, icepack |
| `reports/formal_*.log`, `reports/json/formal*.json` (parsed) | SymbiYosys, Yosys, smtbmc / Z3, ABC (part of Yosys) |
| `reports/*_cocotb.log` | cocotb + Icarus Verilog |
| `reports/coverage*/coverage.info`, `reports/coverage*/annotated/*.sv` | Verilator coverage (`verilator_coverage`), annotating this project's RTL |
| `reports/cleanroom_run_all.log` | the full `make all` console log (all of the above) |
| `docs/img/*.png` | matplotlib (PNG metadata: "Matplotlib version3.11.2"), from this project's scripts |
| `docs/img/depth_emerges.gif` | imageio, from `scripts/quality.py` |

The figures contain text rendered by matplotlib with its bundled default font (DejaVu Sans); only rendered
pixels are included, no font file. All data (photon events, golden outputs) is generated at build time by
`make data` from this project's simulator (`sim/`, `scripts/gen_*.py`) and is git-ignored (`build/`).

## Cited literature

The README cites papers (Coates 1968; Gutierrez-Barragan et al.; three arXiv identifiers) by reference only.
No text, figures or code from them are included.
