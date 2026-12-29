# Equivalent mutants of the run-length RTL (mutation/mutants_rle.py)

A line `- m<id>: <argument>` marks a mutant as argued equivalent; `run_mutants_rle.py` counts it as equivalent only
if no kill column killed it. Each argument says why no input sequence can make the mutant's observable behaviour
(record stream, marker, registers, input handshake timing) differ from the reference.

- m15: first-hop compression also after one hop. With exactly one hop, f_orig's parent already is the root (the
  chase found MT[f_orig] = f_cur and MT[f_cur] = f_cur), so the extra write MT[f_orig] = f_cur stores the value
  already there; it happens in the same S_FCHK cycle as the reference's no-write, so neither MT contents nor any
  cycle count change.
- m23: MT written on an allocation attempt while the label table is full. The write address is next_label[LW-1:0]
  = MAX_LABELS mod 2^LW = 0 and the data is 0: MT[0] is never read (finds start at labels >= 1 taken from the run
  table, MT entries written outside the scan are >= 1 (SVA a_mt_le), the scanner reads labels 1..n_used), and the
  scanner's clearing pass never needs MT[0]. Timing is unchanged (same state sequence).
- m24: run table written for a dropped run (label table full). The write goes to slot k of the current row with
  label bits 0, but k is not incremented, so the slot is either overwritten by the next run of the row or lies at
  an index >= n_prev when the row becomes the previous row; the head register only uses entries with j < n_prev
  (h_v). The frame is flagged overflow, which suppresses every record, and the counts do not depend on the run
  table, so no output changes.
- m34: merge without the empty-first-operand shortcut. ft_merge(a, b) is only called with a = FT[lo] (union) or
  a = FT[L] (flush). Both are roots allocated in this frame, and an allocation writes FT[n] = run features with
  area >= 1; unions and flushes only add area. So a.area != 0 whenever the function is evaluated and the removed
  branch is never taken; the area-0 test of b remains.
- m65: eof bit of an entry not masked with abort. rle_guard drives o_eof = 0 on every abort beat (the abort
  branches set only o_valid / o_abort), so i_eof && !i_abort == i_eof for every beat the extractor accepts.
- m80: read-override flag rd_ver reset to 1. The override only selects s_axil_rdata, which the master may sample
  only while RVALID is 1. RVALID rises one cycle after an AR handshake, and that same handshake rewrites rd_ver from
  the read address; RVALID is 0 out of reset. So the reset value of rd_ver is never visible on an accepted read.
