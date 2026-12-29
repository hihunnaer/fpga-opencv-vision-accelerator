"""pyuvm tests for ccl_top (run through cocotb on Icarus; see tb/pyuvm/Makefile).

  RandomTest      pure random density frames, uniformly random sizes/config/knobs
  ConstrainedTest constrained-random sequence library (seq_lib.constrained_item)
  DirectedTest    hand-made corner frames: register map, sizes, occupancy sweep, overflow, chain-depth
                  constructions x back-pressure, merges per row, malformed frames, config chaos, frame_id wrap
Seed: SEED env var; frame budget: NFRAMES env var (Random/Constrained).
"""
from __future__ import annotations

import numpy as np
import pyuvm

import seq_lib as L
from axil_agent import AxilReadSeq, AxilWriteSeq, ReadStatusSeq
from ccl_common import MAX_LABELS, MAX_W, REG
from env import CclBaseTest, FrameStreamVSeq
from golden import stimgen as G


@pyuvm.test()
class RandomTest(CclBaseTest):
    strategy = "random"

    async def stimulus(self):
        n = self.nframes or 400
        items = [L.random_item(self.rng, i) for i in range(n)]
        await FrameStreamVSeq("random", self.env, items, rng=self.rng).start()


@pyuvm.test()
class ConstrainedTest(CclBaseTest):
    strategy = "constrained"

    async def stimulus(self):
        n = self.nframes or 400
        items = []
        for i in range(n):
            it = L.constrained_item(self.rng, i)
            items.append(it)
        if items and items[-1].malformed == "mid_sof":
            items.append(L.item_from_mask(G.shape("rects", 16, 16, 1), self.rng, "tail"))
        # first half serialized (register checks after each frame), second half back-to-back (overlap)
        half = len(items) // 2
        while half < len(items) and items[half - 1].malformed == "mid_sof":
            half += 1
        await FrameStreamVSeq("constrained_ser", self.env, items[:half], rng=self.rng, reg_poke_prob=0.15).start()
        await FrameStreamVSeq("constrained_b2b", self.env, items[half:], serialize=False, rng=self.rng).start()


MOTIF1 = np.array([[0, 0, 1], [1, 1, 0], [0, 0, 0]], np.uint8)
MOTIF2 = np.array([[0, 0, 0, 0, 0, 0, 1], [0, 0, 1, 0, 1, 1, 0], [1, 1, 0, 1, 0, 0, 0], [0] * 7], np.uint8)


def embed(mot, h, w, y=1, x=1):
    m = np.zeros((h, w), np.uint8)
    m[y:y + mot.shape[0], x:x + mot.shape[1]] = mot
    return m


@pyuvm.test()
class DirectedTest(CclBaseTest):
    strategy = "directed"

    async def register_checks(self):
        sq = self.env.axil.seqr
        # reset values of every register + unmapped addresses (+ an unaligned alias of VERSION)
        await AxilReadSeq("rd_all", list(REG.values()) + [0x34, 0x40, 0xFC, 0x31]).start(sq)
        # writes to RO / unmapped registers are ignored; byte strobes on RW registers
        await AxilWriteSeq("wr_ro", [(REG["BLOB_COUNT"], 0xFFFF), (REG["FRAME_COUNT"], 0x55),
                                     (REG["VERSION"], 0), (0x80, 0x1234),
                                     (REG["THRESH"], 0x12345678, 0x0), (REG["MIN_AREA"], 0xFFFFFFFF, 0x2),
                                     (REG["WIDTH"], 0xABCD0101, 0x1)], self.rng).start(sq)
        await AxilReadSeq("rd_back", [REG["BLOB_COUNT"], REG["FRAME_COUNT"], REG["VERSION"], 0x80,
                                      REG["THRESH"], REG["MIN_AREA"], REG["WIDTH"]]).start(sq)

    def items(self):
        r = self.rng
        I = L.item_from_mask
        bps = ["none", "low", "high"]
        it = []
        # ---- sizes / trivial frames
        it += [I(np.ones((1, 1), np.uint8), r, "1x1_fg", morph=0, min_area=0, bp="none"),
               I(np.zeros((1, 1), np.uint8), r, "1x1_bg", morph=0, min_area=0, bp="low"),
               I(np.ones((1, MAX_W), np.uint8), r, "row_full", morph=0, min_area=0, bp="high"),
               I(np.ones((MAX_W, 1), np.uint8), r, "col_full", morph=0, min_area=0),
               I(G.checkerboard(1, MAX_W), r, "row_checker", morph=0, min_area=0),
               I(G.empty(MAX_W, MAX_W), r, "empty64", morph=0, min_area=0),
               I(G.full(MAX_W, MAX_W), r, "full64", morph=0, min_area=0, bp="high"),
               I(G.checkerboard(63, 63), r, "checker63", morph=0, min_area=0),
               I(G.spiral(MAX_W, MAX_W, 0, 2), r, "spiral64", morph=0, min_area=0)]
        for (y, x) in [(0, 0), (0, MAX_W - 1), (MAX_W - 1, 0), (MAX_W - 1, MAX_W - 1), (31, 32)]:
            m = np.zeros((MAX_W, MAX_W), np.uint8)
            m[y, x] = 1
            it.append(I(m, r, f"pix_{y}_{x}", morph=0, min_area=0))
        it.append(I(G.border_blobs(33, 47), r, "border", morph=0, min_area=0))
        # ---- label occupancy deciles, exact capacity, overflow, recovery
        cap = MAX_LABELS - 1
        for d in range(10):
            n = max(1, (d * cap + cap // 2) // 10)
            it.append(I(L.lattice_labels(MAX_W, MAX_W, n), r, f"lattice_n{n}", morph=0, min_area=0, bp=bps[d % 3]))
        it.append(I(L.lattice_labels(MAX_W, MAX_W, cap), r, "lattice_cap", morph=0, min_area=0))
        it.append(I(L.lattice_labels(MAX_W, MAX_W, cap + 1), r, "lattice_cap+1", morph=0, min_area=0))
        it.append(I(G.dot_lattice(MAX_W, MAX_W, 0, 2), r, "lattice2_ovf", morph=0, min_area=0, bp="high"))
        it.append(I(G.random_rects(MAX_W, MAX_W, 3), r, "recovery", morph=0, min_area=0))
        it.append(I(G.dot_lattice(MAX_W, MAX_W, 0, 5), r, "lattice5_169", morph=0, min_area=0))
        # ---- merges per row: 0, 1, 2-3, >=4
        for teeth in (1, 2, 3, 4, 6, 32):
            it.append(I(L.comb_merges(12, MAX_W, teeth), r, f"comb{teeth}", morph=0, min_area=0))
        it.append(I(G.staircase(MAX_W, MAX_W, 0, 1), r, "staircase", morph=0, min_area=0))
        # ---- merge-chain depth x back-pressure (depth 0, 1, 2, 3, 4, 5)
        for bp in bps:
            it.append(I(embed(np.zeros((2, 2), np.uint8), 8, 8), r, "depth0", morph=0, min_area=0, bp=bp))
            it.append(I(embed(MOTIF1, 8, 8), r, "depth1", morph=0, min_area=0, bp=bp))
            it.append(I(embed(MOTIF2, 8, 12), r, "depth2", morph=0, min_area=0, bp=bp))
            for d in (3, 4, 5):
                mot = L.MOTIFS[d]
                it.append(I(embed(mot, mot.shape[0] + 2, mot.shape[1] + 2), r, f"depth{d}", morph=0, min_area=0,
                            bp=bp))
            it.append(I(L.chain_frame(MAX_W, MAX_W, r, n=6, noise=0.03), r, "chains64", morph=0, min_area=0, bp=bp))
        # ---- config paths: POLARITY / MASK_MODE / MORPH_EN / MIN_AREA / chaos
        for mode in ("pol0", "pol1", "mask"):
            it.append(I(G.random_rects(40, 50, 7), r, f"mode_{mode}", mode=mode, morph=0, min_area=0))
        for t in (0, 127, 254, 255):
            img = G.blobs_gray(48, 64, 11 + t, n=10)
            c = L.default_cfg(64, 48)
            c.update(THRESH=t, POLARITY=t % 2, MORPH_EN=1, MIN_AREA=4)
            from video_agent import FrameItem
            it.append(FrameItem("gray", img=img, cfg=c, gap=0.2, bp=r.choice(bps), tag=f"gray_t{t}"))
        it.append(I(G.salt(MAX_W, MAX_W, 3, 0.3), r, "morph_salt", morph=1, min_area=0))
        for ma in (1, 2, 5, 50, 4096, (1 << 21) - 1):
            it.append(I(G.random_rects(MAX_W, MAX_W, ma), r, f"min_area{ma}", morph=0, min_area=ma))
        for k in range(3):
            it.append(I(G.pcb_defect_mask(MAX_W, MAX_W, k), r, "chaos", chaos=True, bp=bps[k]))
        # ---- malformed frames
        mal = []
        a = I(G.random_rects(10, 12, 1), r, "early_eol_first", morph=0)
        L.make_malformed(a, "early_eol", r); a.mal_pos = 0; mal.append(a)
        a = I(G.random_rects(10, 12, 2), r, "early_eol_mid", morph=0)
        L.make_malformed(a, "early_eol", r); a.mal_pos = 5 * 12 + 3; mal.append(a)
        a = I(G.full(9, 1), r, "late_eol_w1", morph=0)
        L.make_malformed(a, "late_eol", r); a.mal_pos = 4; mal.append(a)
        a = I(G.random_rects(10, 12, 3), r, "late_eol_last_row", morph=0)
        L.make_malformed(a, "late_eol", r); a.mal_pos = 9 * 12 + 11; mal.append(a)
        a = I(G.random_rects(10, 12, 4), r, "mid_sof_1", morph=0)
        L.make_malformed(a, "mid_sof", r); a.mal_pos = 1; mal.append(a)
        mal.append(I(G.random_rects(8, 8, 5), r, "after_mid_sof", morph=0))
        a = I(G.random_rects(10, 12, 5), r, "mid_sof_mid", morph=0)
        L.make_malformed(a, "mid_sof", r); a.mal_pos = 47; mal.append(a)
        a = I(G.random_rects(10, 12, 6), r, "mid_sof_last", morph=0)  # SOF instead of the very last pixel
        L.make_malformed(a, "mid_sof", r); a.mal_pos = 119; mal.append(a)
        mal.append(I(G.random_rects(8, 8, 6), r, "after_mid_sof2", morph=0))
        a = I(G.random_rects(10, 12, 7), r, "stray", morph=0)
        L.make_malformed(a, "stray", r); mal.append(a)
        a = I(G.dot_lattice(MAX_W, MAX_W, 0, 2), r, "ovf_then_early_eol", morph=0)
        L.make_malformed(a, "early_eol", r); a.mal_pos = 40 * MAX_W + 10; mal.append(a)
        a = I(G.random_rects(MAX_W, MAX_W, 8), r, "morph_abort", morph=1)
        L.make_malformed(a, "late_eol", r); a.mal_pos = 20 * MAX_W + MAX_W - 1; mal.append(a)
        mal.append(I(G.random_rects(MAX_W, MAX_W, 9), r, "recovery2", morph=1, min_area=0))
        it += mal
        return it

    async def stimulus(self):
        await self.register_checks()
        await FrameStreamVSeq("directed", self.env, self.items(), rng=self.rng, clear_prob=0.3).start()
        # back-to-back block: SOF of frame N+1 waits while frame N is in flight; frame_id wraps past 255
        r = self.rng
        b2b = []
        for i in range(300):
            h, w = r.randint(1, 3), r.randint(1, 3)
            b2b.append(L.item_from_mask(G.random_density(h, w, 0.5, i), r, "b2b_tiny", morph=0, min_area=0,
                                        gap=0.0))
        await FrameStreamVSeq("b2b", self.env, b2b, serialize=False, rng=r).start()
        await ReadStatusSeq().start(self.env.axil.seqr)
