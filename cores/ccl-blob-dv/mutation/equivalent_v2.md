# v2.0 mutants argued equivalent (read by mutation/run_mutants_v2.py; one `## m<id>` section each)

A mutant is listed here only if it survived every kill column AND an argument shows that no input allowed by the
interface contract (docs/spec_v2.md) can distinguish it from the original. Survivors without such an argument are
reported as surviving non-equivalent mutants (score counts them against us).

History: the first campaign (114 mutants, 22-frame suite) left 7 survivors. Three of them were test gaps, not
equivalents, and were closed with new stimulus: m25 (find depth >= 4 never reached -> `deep_find4` stress frame,
a 4-hop find found by a model-level search; it also covers the last unhit line of cca_link_core), m102 and m107
(no ground-chain tie d_rho == 0 / d_z == 0 -> `ground_tie_h0` frame, H_SENSOR = 0 and ranges 1, 2, 2 on rings 0..2).
The remaining four are argued below.

Second campaign (after the independent review, BUG-21 and BUG-22): the mutant set grew to 142 (reset mutants m85,
m131, m132; rimg_top m201-m209; rimg_regs m221-m234; m86 / m87 for the BUG-22 timing restructuring), the suites gained the reset run and register writes in flight, and the
result cache is keyed on the sources, so every mutant was rerun on the fixed RTL. In the first try of the new
rimg_top mutants, m205 / m206 / m207 (DBG_EN, WRAP_EN, A_UP taken from the register instead of the frame latch)
survived: no in-flight configuration change toggled those fields while a wrap pair was present. The suite now
writes a configuration that flips DBG_EN, WRAP_EN and the up / wrap link constants while a wrap-car frame streams
in (and back); all three are killed. No new equivalent mutant was needed.

v2.1 campaign (items 3 / 2 / 1: 177 mutants): the first run on the final RTL left 16 non-equivalent survivors
(90.8 %), all new v2.1 mutants. 13 were test gaps and were closed with new stimulus, also added to the regression:
the kerb-rule corner frames `boundary_kerb_a` / `boundary_kerb_dmin0` (tb/v2/stress_patterns.kerb_boundary:
d_rho == 0 / 1 / KERB_DRHO_MIN / KERB_DRHO, dz == +-KERB_H, z == Z_MAX_GND, old- and new-base paths, consecutive
kerb steps; m151, m154, m156), UP_RING / KERB_* configurations written while the previous wrap-car frame streams
in (UP_RING 0 with theta-15 A_UP and the kerb off, then UP_RING 1 with a wide kerb; m141, m142, m207, m210-m213,
m235, m238), and a reset suite whose last frames run on the reset values so the final read-back checks them (m236).
The rerun still left m154 (the drop corner dz == -(KERB_H + 1) was reachable only on the new-base path: two ring
steps passed the slope test) and m207 (A_UP from the register instead of the frame latch: c4 of this suite still
had UP_RING = 1, so no frame used the A_UP register while it changed); kerb frame A now uses a small slope limit
(TAN 60) so every corner is hit on both paths, c4 has UP_RING = 0 as in the regression, and c6 writes a different
A_UP. The other three are reset mutants of v2.1 registers, argued below.

## m162 kerb flag g_kerb not reset
`g_kerb` is read only in `kerb5 = !g_kerb && ...`, and `kerb5` reaches `gnd5` only through `chain5` when
`seededq = (xc != 0) && g_seed`. `g_seed` IS reset, and it becomes 1 only in a cycle with `vc && gnd5` (seed or
chain pixel: `g_seed <= gnd5 || seededq`), the same cycle in which the `if (gnd5)` branch writes `g_kerb`. So after
a reset no value of `g_kerb` is consumed before it has been written by a pixel of the new stream; a stale value
cannot change any classification. Equivalent for every reset point.

## m166 previous-decision flag g_upd not reset
`g_upd` is rewritten on every `ce` cycle (`g_upd <= vc && gnd5`) and selects between the old- and new-base results
for the pixel in the SC stage (`vldc`). After a reset all pipeline valid bits are 0; a pixel needs at least six
`ce` cycles (S1..SQ) to reach the SC stage, and the first of those `ce` cycles already overwrites `g_upd` with 0
(`vc` = 0). The stale value is therefore never used for a valid pixel. Equivalent for every reset point and any
back-pressure pattern (`ce` low freezes both the pipeline and `g_upd`).

## m169 run-accumulation stage valid pa_v not reset
A stale `pa_v = 1` after reset executes `fb <= run; run <= pa_cont ? ft_merge(run, pa_rec) : pa_rec` once, in the
first cycle out of reset. `run`, `fb`, `pa_cont` and `pa_rec` are all reset to 0, so that write stores `fb = 0`
and `run = pa_rec = 0`: exactly their reset values. During reset the else branch (the only reader) does not
execute. No observable difference for any reset point.

## m8 label priority up before left
`lf = do_union ? lo : (l_left != 0) ? l_left : (l_up != 0) ? l_up : alloc` versus the mutant's swapped order
`(l_up != 0) ? l_up : (l_left != 0) ? l_left`. The two orders differ only when both l_left and l_up are non-zero
and different. Both non-zero means l_left == D and l_up == c_root, so then
`do_union = i_obst && l_left != 0 && l_up != 0 && D != c_root` is 1 and the
`do_union ? lo` branch is taken before either order is evaluated (for a non-obstacle pixel lf is 0 earlier still).
When both are non-zero and equal, both orders return the same value. `cont`, `need_alloc` and the union datapath do
not use this expression. Hence lf is identical on every input: equivalent.

## m9 left label not masked at ring 0
The mutant drops the `x != 0` term from `l_left = (x != 0 && i_ll) ? D : 0`. Contract (spec section 5, front-end
output): there is no left link on ring 0. rimg_fe enforces it structurally (`okl6 <= o5 && (x5 != 0) && lft_o`,
so `m_ll` is 0 whenever the ring index is 0), checked by SVA `a_fe_ll_edge`; the core-level exhaustive and the formal
environment only generate contract-valid link images (no left link on ring 0). With i_ll == 0 at x == 0 both
expressions give 0. Equivalent for every contract-valid input; the term is defensive redundancy in the core.

## m46 union merge operands swapped
`ft_merge(u_loq, u_hiq)` vs `ft_merge(u_hiq, u_loq)` (S_UN4; the result is written to FT[lo] in both cases).
ft_merge is symmetric when both operands are non-empty: counts and sums are added, every min / max field takes the
min / max of the two operands. An operand CAN be empty (count 0): a label allocated in the current row whose run has
not been flushed yet still has the all-zero record written at allocation (`ft_wd = '0`), and the pixel-path union
merges it with the up root (an earlier review of this argument wrongly assumed every operand holds at least one
pixel). At most one operand can be empty: the up root c_root got its pixels in an earlier row, and every run of
an earlier row was flushed (at the run's end or at the end of the row) before the current row started, so its count
is >= 1; during the wrap pass every run has been flushed, so both counts are >= 1. With exactly one empty operand
ft_merge returns the other operand in either order (`a` empty -> `b`, `b` empty -> `a`). (Even two empty operands
would give the same all-zero record: a count-0 record is only ever written by allocation.) Identical writes on every
input: equivalent.

## m123 z_cm with a logical shift
`zcm5 <= 16'(zcpc >>> 15)` vs `16'(zcpc >> 15)` with `zcpc` declared `logic signed [31:0]` (v2.1: the register
of the new SC stage, a copy of the former `zcpq`). The arithmetic and the logical shift differ only in the 15 bits
shifted in at the top (result bits [31:17]); the 16-bit truncation keeps result bits [15:0] = zcpc[30:15] in both
cases. Equivalent for every value of zcpc.
