"""Environment, virtual sequence and base test for ccl_top."""
from __future__ import annotations

import json
import os
import random
import time

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge, with_timeout
from pyuvm import ConfigDB, uvm_env, uvm_sequence, uvm_test

import ccl_coverage as cov
from axil_agent import (AxilAgent, AxilReadSeq, AxilWriteSeq, ClearStatusSeq, ProgramConfigSeq,
                        ReadStatusSeq)
from ccl_common import MAX_LABELS, MAX_W, REG, RW_REGS, repo_root
from record_agent import RecordAgent
from reg_model import RegMirror, RegPredictor
from scoreboard import CoverageCollector, Scoreboard
from video_agent import EnvCfg, VideoAgent


class CclEnv(uvm_env):
    def build_phase(self):
        self.video = VideoAgent("video", self)
        self.record = RecordAgent("record", self)
        self.axil = AxilAgent("axil", self)
        self.predictor = RegPredictor("predictor", self)
        self.scoreboard = Scoreboard("scoreboard", self)
        self.coverage = CoverageCollector("coverage", self)

    def connect_phase(self):
        self.axil.monitor.ap.connect(self.predictor.analysis_export)
        self.axil.monitor.ap.connect(self.scoreboard.axil_imp)
        self.video.monitor.ap.connect(self.scoreboard.frame_imp)
        self.video.monitor.sof_ap.connect(self.scoreboard.sof_imp)
        self.video.monitor.stray_ap.connect(self.scoreboard.stray_imp)
        self.record.monitor.ap.connect(self.scoreboard.group_imp)
        self.scoreboard.result_ap.connect(self.coverage.analysis_export)


class OneItemSeq(uvm_sequence):
    def __init__(self, name, item):
        super().__init__(name)
        self.item = item

    async def body(self):
        await self.start_item(self.item)
        await self.finish_item(self.item)


class FrameStreamVSeq(uvm_sequence):
    """Virtual sequence: for each FrameItem program the config (AXI agent), set the record-agent knob, stream the
    frame (video agent); in serialized mode wait for its marker and read/check the RO registers."""

    def __init__(self, name, env, items, serialize=True, rng=None, read_regs=True, clear_prob=0.2,
                 reg_poke_prob=0.0):
        super().__init__(name)
        self.reg_poke_prob = reg_poke_prob
        self.env = env
        self.items = items
        self.serialize = serialize
        self.rng = rng or random.Random(0)
        self.read_regs = read_regs
        self.clear_prob = clear_prob

    async def wait_markers(self, timeout_us=20000):
        sb = self.env.scoreboard
        target = self.env.video.monitor.nframes
        while sb.markers < target:
            sb.marker_event.clear()
            await with_timeout(sb.marker_event.wait(), timeout_us, "us")
        # spec 3.5: the marker is pushed into the record FIFO *before* the RO registers are updated
        # (scanner done -> core frame_done -> axil_regs capture). With an empty FIFO the marker can be seen on
        # m_axis up to ~2 cycles before the registers change, so software waits a few cycles before reading.
        await ClockCycles(cocotb.top.clk, 4)

    async def chaos(self):
        mon = self.env.video.monitor
        await mon.sof_event.wait()
        await ClockCycles(cocotb.top.clk, 2)
        r = self.rng
        writes = [(REG["THRESH"], r.randrange(256)), (REG["POLARITY"], r.randrange(2)),
                  (REG["MASK_MODE"], r.randrange(2)), (REG["MORPH_EN"], r.randrange(2)),
                  (REG["MIN_AREA"], r.randrange(1 << 21)), (REG["WIDTH"], r.randint(1, MAX_W)),
                  (REG["HEIGHT"], r.randint(1, MAX_W))]
        r.shuffle(writes)
        await AxilWriteSeq("chaos", writes, r).start(self.env.axil.seqr)

    async def body(self):
        env = self.env
        cfgobj = ConfigDB().get(None, "", "ENV_CFG")
        prev_mid_sof = False
        for i, it in enumerate(self.items):
            await ProgramConfigSeq("cfg", it.cfg, env.predictor.mirror, force=self.rng.random() < 0.05,
                                   rng=self.rng).start(env.axil.seqr)
            cfgobj.bp_level = it.bp
            env.video.monitor.sof_event.clear()
            ch = cocotb.start_soon(self.chaos()) if it.chaos else None
            await OneItemSeq("frame", it).start(env.video.seqr)
            if ch is not None:
                await ch
            if it.malformed == "mid_sof":
                prev_mid_sof = True
                continue
            if self.serialize:
                await self.wait_markers()
                if self.read_regs:
                    await ReadStatusSeq().start(env.axil.seqr)
                    if self.rng.random() < self.reg_poke_prob:
                        # random register access: any address (incl. unmapped) read, or an ignored RO write
                        r = self.rng
                        if r.random() < 0.8:
                            await AxilReadSeq("poke_rd", [r.randrange(0, 0x40, 4)]).start(env.axil.seqr)
                        else:
                            ro = r.choice([REG["BLOB_COUNT"], REG["LABELS_USED"], REG["STALL_CYCLES"],
                                           REG["FRAME_COUNT"], REG["VERSION"], 0x3C])
                            await AxilWriteSeq("poke_wr", [(ro, r.randrange(1 << 32))], r).start(env.axil.seqr)
                            await AxilReadSeq("poke_rd", [ro]).start(env.axil.seqr)
                    if self.rng.random() < self.clear_prob:
                        await ClearStatusSeq(bits=self.rng.choice([1, 2, 3]), rng=self.rng).start(env.axil.seqr)
            prev_mid_sof = False
        assert not prev_mid_sof, "a mid_sof item must be followed by a frame"
        await self.wait_markers()
        await ReadStatusSeq().start(env.axil.seqr)


class CclBaseTest(uvm_test):
    """Base test: env, clock/reset, seed handling, end-of-test reporting (json + coverage yaml + curve)."""

    strategy = "base"

    def build_phase(self):
        self.seed = int(os.environ.get("SEED", "1"))
        self.nframes = int(os.environ.get("NFRAMES", "0")) or None
        ConfigDB().set(None, "*", "SEED", self.seed)
        ConfigDB().set(None, "*", "ENV_CFG", EnvCfg())
        ConfigDB().set(None, "*", "REG_MIRROR", RegMirror())
        self.env = CclEnv("env", self)
        self.rng = random.Random(f"{self.strategy}-{self.seed}")

    async def reset(self):
        d = cocotb.top
        cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
        d.rst.value = 1
        await ClockCycles(d.clk, 5)
        d.rst.value = 0
        await ClockCycles(d.clk, 2)

    async def run_phase(self):
        self.raise_objection()
        self.t0 = time.time()
        await self.reset()
        self.logger.info(f"{self.strategy}: seed={self.seed} MAX_W={MAX_W} MAX_LABELS={MAX_LABELS}")
        await self.stimulus()
        await ClockCycles(cocotb.top.clk, 20)
        self.drop_objection()

    async def stimulus(self):
        raise NotImplementedError

    def report_phase(self):
        sb = self.env.scoreboard
        rm = self.env.record.monitor
        wall = time.time() - self.t0
        cyc = int(cocotb.utils.get_sim_time("ns") // 10)
        summ = sb.summary()
        summ.update(test=type(self).__name__, strategy=self.strategy, seed=self.seed, wall_s=round(wall, 1),
                    sim_cycles=cyc, cycles_per_s=round(cyc / max(wall, 1e-6)),
                    m_axis_stability_errors=rm.stability_errors, m_axis_stall_beats=rm.stall_beats,
                    coverage_pct=round(cov.total_percent(), 2),
                    coverage_items={k: round(v.cover_percentage, 2) for k, v in cov.db().items()
                                    if k.count(".") == 2},
                    aborted_frame_stalls=sb.aborted_stalls[:50])
        out = os.path.join(repo_root(), "reports", "coverage", "runs")
        os.makedirs(out, exist_ok=True)
        stem = f"{out}/{type(self).__name__}_s{self.seed}"
        cov.db().export_to_yaml(f"{stem}.yml")
        with open(f"{stem}.json", "w") as f:
            json.dump(summ, f, indent=1)
        with open(f"{stem}_curve.csv", "w") as f:
            f.write("frames,coverage_pct\n")
            for n, p in self.env.coverage.curve:
                f.write(f"{n},{p}\n")
        cov.db().report_coverage(self.logger.info, bins=False)
        self.logger.info(f"SUMMARY {json.dumps({k: v for k, v in summ.items() if k not in ('coverage_items', 'aborted_frame_stalls')})}")
        assert sb.mismatches == 0, f"{sb.mismatches} mismatches: {sb.errors[:3]}"
        assert rm.stability_errors == 0
        assert summ["frames"] > 0
