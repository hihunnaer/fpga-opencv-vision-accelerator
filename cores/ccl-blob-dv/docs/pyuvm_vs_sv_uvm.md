# UVM methodology implemented in pyuvm (ccl_top environment)

The testbench in `tb/pyuvm/` is **UVM methodology implemented in pyuvm 5.0** (the Python implementation of the
IEEE 1800.2 class library) running on cocotb 2.1 + Icarus 12. It follows the UVM architecture: agents, sequences,
TLM analysis, a predictor/scoreboard, functional coverage, phases and objections. It is not SystemVerilog UVM, and
it does not claim to be. The table below maps each piece to its SV-UVM counterpart, and the section after it lists
what is different.

## Class mapping

| SV UVM | pyuvm (this TB) | Where | Notes |
|---|---|---|---|
| `uvm_test` | `uvm_test` subclasses `CclBaseTest` -> `RandomTest`, `ConstrainedTest`, `DirectedTest`, registered with `@pyuvm.test()` | `env.py`, `test_ccl.py` | `@pyuvm.test()` wraps the class in a `cocotb.test`; select one with `COCOTB_TEST_FILTER` (`make random` etc.) |
| `uvm_env` | `CclEnv(uvm_env)` | `env.py` | builds 3 agents, the predictor, the scoreboard and the coverage collector |
| `uvm_agent` | `VideoAgent`, `RecordAgent`, `AxilAgent` | `*_agent.py` | the record agent is a reactive (slave) agent with no sequencer |
| `uvm_sequencer #(REQ)` | `uvm_sequencer` | agents | untyped in Python |
| `uvm_driver #(REQ)` | `VideoDriver` (TVALID-gap knob, holds the beat until TREADY), `RecordDriver` (random TREADY, back-pressure knob), `AxilDriver` (AW/W skew) | agents | `seq_item_port.get_next_item()/item_done()` as in SV |
| `uvm_monitor` | `VideoMonitor` (frame reconstruction, SOF/EOL classification), `RecordMonitor` (5k+2 beat groups, stability check), `AxilMonitor` | agents | they sample at `RisingEdge(clk)` instead of using a virtual interface clocking block |
| `uvm_sequence_item` | `FrameItem`, `AxilItem` | agents | no field macros: `__str__` / plain attributes |
| `uvm_sequence` / virtual sequence | `ProgramConfigSeq`, `ReadStatusSeq`, `ClearStatusSeq`, `AxilWriteSeq/ReadSeq`, `OneItemSeq`, `FrameStreamVSeq` (virtual sequence across the AXI and video sequencers) | `axil_agent.py`, `env.py` | `await seq.start(seqr)`; `start_item/finish_item` as in SV |
| sequence library | `seq_lib.py` (`random_item`, `constrained_item`, motifs, lattices, malformed frames) | `seq_lib.py` | plain seeded Python generators that build items |
| `uvm_analysis_port` / `uvm_analysis_imp` | `uvm_analysis_port`; multiple write imps via `uvm_subscriber.uvm_AnalysisImp(name, parent, write_fn)` | `scoreboard.py` | stands in for SV's `` `uvm_analysis_imp_decl `` |
| `uvm_subscriber` | `RegPredictor`, `CoverageCollector` | `reg_model.py`, `scoreboard.py` | |
| `uvm_scoreboard` | `Scoreboard(uvm_component)`: predictor (golden `ccl_model.pipeline`) + in-order comparator + register checks + OpenCV cross-check | `scoreboard.py` | pyuvm has no separate scoreboard base class, and SV's is an empty shell too |
| `uvm_reg_block` + `uvm_reg_predictor` | `RegMirror` + `RegPredictor` (a hand-written mirror) | `reg_model.py` | pyuvm has a `uvm_reg` layer, but it is not used here: 13 registers, and a hand mirror is easier to read |
| `uvm_config_db#(T)::set/get` | `ConfigDB().set(None, "*", "SEED", ...)`, `ConfigDB().get(self, "", "ENV_CFG")` | `env.py`, agents | same hierarchical wildcard semantics |
| config object (`uvm_object`) | `EnvCfg` (back-pressure knob), `RegMirror` | `video_agent.py` | |
| objections | `self.raise_objection()` / `self.drop_objection()` in `CclBaseTest.run_phase` | `env.py` | |
| phases | `build_phase`, `connect_phase`, `start_of_simulation_phase`, `run_phase` (async), `check_phase`, `report_phase` | everywhere | only the common phases: no run-time sub-phases (`reset/configure/main/shutdown`), no phase jumping or domains |
| factory (`type_id::create`, `set_type_override_by_type`) | available (`uvm_factory().set_type_override_by_type(A, B)`, `Cls.create(name, parent)`); the env builds components directly | | overriding e.g. `RecordDriver` with a burstier one works the same way as in SV |
| `uvm_report_*` / verbosity | `self.logger` (Python `logging`) | | |
| covergroup / coverpoint / cross | cocotb-coverage `CoverPoint` / `CoverCross` decorators sampled by `CoverageCollector` | `ccl_coverage.py` | see the differences below |
| `$urandom` / `randomize() with {}` | `random.Random(f"{strategy}-{seed}")` and `numpy.random.default_rng` | `seq_lib.py` | procedural, not solver-based |
| UCDB merge / `vcover merge` | `cocotb_coverage.coverage.merge_coverage` over per-run YAML | `closure.py` | |
| SVA (`assert property`) | **not available in Icarus**. The record monitor does a procedural stability check on m_axis; concurrent SVA (`tb/sva/ccl_sva.sv`) runs separately on Verilator | | |

## What is NOT equivalent

* **No constraint solver.** SV `rand` fields with `constraint` blocks and `randomize()` have no counterpart here.
  Stimulus is built procedurally by seeded generators (`random.Random`, NumPy). Distributions are written by hand
  (`pick_size`, weighted shape choice in `constrained_item`), and implications are coded as `if` statements. A
  run is reproducible from `SEED` only. There is no `solve...before`, no `dist`, and no randomization of an
  arbitrary object graph.
* **Covergroup semantics differ.** cocotb-coverage bins are Python values matched by a relation function, with no
  automatic bins, no `illegal_bins`, no transition bins and no per-instance options. `ign_bins` exists only on
  crosses. Excluding a coverpoint bin means leaving it out and recording the argument in `ccl_coverage.EXCLUDED`.
  Sampling is an explicit function call (`sample_frame(...)`), not a clocking event. Non-exclusive bins (frame
  size, config mode) use `inj=False`. Hit counts merge across runs through YAML, without UCDB semantics such as
  test-plan linking or per-test attribution.
* **No SVA and no clocking blocks.** Icarus 12 does not run concurrent assertions. The protocol checks done here
  are procedural (monitor stability check, scoreboard checks). The concurrent properties in `tb/sva/` run in the
  Verilator flow. Drivers and monitors sample at `RisingEdge` with cocotb's pre-NBA values, which plays the role
  of a clocking block's input skew.
* **No virtual interfaces.** Components reach the DUT through `cocotb.top` handles.
* **Phasing.** Only the common phases exist, all `run_phase` coroutines start together, and there is no
  reset/main/shutdown phase scheduling. The monitors wait for reset release themselves (`wait_reset_done`).
* **TLM.** Analysis writes are synchronous Python calls. Blocking TLM ports exist in pyuvm but are not needed here.
* **Performance.** Python runs on every clock edge (≈8-10 k cycles/s on Icarus), so frames are capped at 64x64 and
  the volume work (1024x1024, 4096 labels) stays in the Verilator flow.
* **Register layer.** pyuvm has a `uvm_reg` port, but this TB uses a small hand-written mirror, with no
  frontdoor/backdoor abstraction and no built-in register sequences (`uvm_reg_hw_reset_seq` equivalents are
  written as directed reads in `DirectedTest.register_checks`).
