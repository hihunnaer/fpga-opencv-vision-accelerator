# Mutation campaign, label-recycling core (rtl/cca_core_rc.sv, source-level mutants)

54 mutants, 47 killed, 7 argued equivalent (mutation/equivalent_rc.md), score 100.0 % of non-equivalent; surviving non-equivalent: none. Reference (m0) passes every column: True.

| method | killed | only killer of |
|---|---|---|
| directed | 44 | [30, 33, 35, 46] |
| exhaustive4x4 | 31 | - |
| exh_tight | 40 | [11] |
| exh_under | 41 | [1, 2] |
| vl_random | 38 | - |
| sva | 35 | - |

| # | area | mutation | directed | exhaustive4x4 | exh_tight | exh_under | vl_random | sva | SVA assertions | equivalent |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | FL | allocate even when the free list is empty | survived | survived | survived | killed | survived | survived |  |  |
| 2 | FL | free-list empty flag never set on allocation | survived | survived | survived | killed | survived | survived |  |  |
| 3 | FL | allocation does not advance the head pointer | killed | killed | killed | killed | killed | killed | a_rc_live_count |  |
| 4 | FL | completed root not pushed back (head pointer not decremented) | killed | killed | killed | killed | killed | killed | a_rc_live_count |  |
| 5 | FL | completed root written to the head slot instead of head-1 | killed | killed | killed | killed | killed | killed | a_rc_alloc_free |  |
| 6 | FL | pushed-back label taken from re_mt instead of re_c | survived | survived | survived | survived | survived | survived |  | yes |
| 7 | FL | killed (hi) label not written to the pending list | killed | killed | killed | killed | killed | killed | a_rc_release_pending |  |
| 8 | FL | pending list tail not advanced on a union | killed | killed | killed | killed | killed | killed | a_rc_live_count |  |
| 9 | FL | labels killed in the current row released one row too early (fp <= wp at every row end) | killed | survived | survived | survived | survived | killed | a_rc_live_count |  |
| 10 | FL | release mark never advanced | killed | killed | killed | killed | killed | killed | a_rc_ptr_order |  |
| 11 | FL | empty flag not recomputed after a release | survived | survived | killed | survived | survived | survived |  |  |
| 12 | FL | empty flag not cleared when a completed root is pushed back | survived | survived | survived | survived | survived | survived |  | yes |
| 13 | FL | free-list prefetch on every accepted pixel (not only on allocation) | killed | killed | killed | killed | killed | killed | a_rc_alloc_free |  |
| 14 | FL | prefetch address FL[rp] instead of FL[rp+1] | killed | killed | killed | killed | killed | killed | a_rc_alloc_free |  |
| 15 | FL | free-list head not refreshed at the row end | killed | killed | killed | killed | killed | killed | a_rc_alloc_free |  |
| 16 | FL | INIT sweep writes FL[i] = i (label 0 becomes allocatable) | killed | killed | killed | killed | killed | killed | a_rc_alloc_free |  |
| 17 | FL | INIT sweep one entry short | killed | killed | killed | killed | killed | killed | a_rc_alloc_free |  |
| 18 | FL | abort does not reset the free-list pointers | killed | survived | killed | killed | killed | killed | a_rc_live_count |  |
| 19 | FL | allocation writes MT[L] = rp instead of L | killed | killed | killed | killed | killed | killed | a_rc_find_depth |  |
| 20 | FL | FT entry not cleared on allocation (a recycled label keeps old features) | killed | killed | killed | killed | killed | killed | a_rc_complete_unref |  |
| 21 | RE | complete without the area != 0 test (duplicate candidates emitted twice) | killed | killed | killed | killed | killed | killed | a_rc_complete_root |  |
| 22 | RE | complete without the root test (killed labels emitted / freed) | killed | killed | killed | killed | killed | killed | a_rc_complete_root |  |
| 23 | RE | complete without the ymax test (open blobs emitted early) | killed | killed | killed | killed | killed | killed | a_rc_complete_unref |  |
| 24 | RE | virtual-row override removed (relies on ymax != y_fin only) | survived | survived | survived | survived | survived | survived |  | yes |
| 25 | RE | ymax compared with y (already incremented) instead of y_fin | killed | killed | killed | killed | killed | killed | a_rc_complete_unref |  |
| 26 | RE | MIN_AREA filter strict (>) | killed | survived | killed | killed | killed | survived |  |  |
| 27 | RE | FT entry of a completed root not cleared | killed | killed | killed | killed | killed | killed | a_rc_complete_root |  |
| 28 | RE | candidate prefetch read always enabled | survived | survived | survived | survived | survived | survived |  | yes |
| 29 | RE | row-end pass entered even with an empty candidate queue | killed | survived | killed | killed | killed | killed | a_rc_complete_root |  |
| 30 | RE | last-candidate test off by one | killed | survived | survived | survived | survived | survived |  |  |
| 31 | RE | candidate count not incremented on a push | killed | killed | killed | killed | killed | killed | a_rc_frame_end |  |
| 32 | RE | candidate queue write disabled | killed | killed | killed | killed | killed | killed | a_rc_frame_end |  |
| 33 | RE | every pixel find pushes a candidate (not only run starts) | killed | survived | survived | survived | survived | survived |  |  |
| 34 | RE | row-prep find of position 0 not queued | killed | killed | killed | killed | killed | killed | a_rc_frame_end |  |
| 35 | RE | position-1 find after position 0 also queued (duplicate candidate) | killed | survived | survived | survived | survived | survived |  |  |
| 36 | RE | candidate index not advanced | killed-timeout | killed-timeout | killed-timeout | killed-timeout | killed-timeout | killed | a_rc_stall_bounded |  |
| 37 | RE | candidate prefetch address ri instead of ri+1 | killed | killed | killed | killed | killed | killed | a_rc_frame_end a_rc_live_bound |  |
| 38 | RE | row index of the finished row not recorded | killed | killed | killed | killed | killed | killed | a_rc_complete_unref a_rc_frame_end |  |
| 39 | VR | virtual row never started (no end-of-frame flush of open blobs) | killed-timeout | killed-timeout | killed-timeout | killed-timeout | killed-timeout | killed | a_rc_in_live |  |
| 40 | VR | virtual-row EOL one pixel early | killed-timeout | survived | killed-timeout | killed-timeout | killed-timeout | killed | a_rc_complete_unref |  |
| 41 | VR | virtual row reads the row buffer as row 0 when y wrapped (y0 without !vrow) | killed | survived | killed | killed | survived | survived |  |  |
| 42 | VR | virtual row of a 1-pixel-wide frame never ends | killed-timeout | survived | killed-timeout | killed-timeout | killed-timeout | killed-timeout |  |  |
| 43 | VR | no EOF marker after an aborted frame | killed-timeout | survived | killed-timeout | killed-timeout | killed-timeout | killed-timeout |  |  |
| 44 | CNT | peak update with >= (equal value rewritten) | survived | survived | survived | survived | survived | survived |  | yes |
| 45 | CNT | peak reset to 0 instead of n_live at the marker | survived | survived | survived | survived | survived | survived |  | yes |
| 46 | CNT | stall counter also counts record back-pressure | killed | survived | survived | survived | survived | survived |  |  |
| 47 | CNT | allocation counter not incremented | killed | killed | killed | killed | killed | survived |  |  |
| 48 | CNT | blob counter not incremented | killed | killed | killed | killed | killed | killed | a_rc_frame_end |  |
| 49 | REC | record length 4 beats | killed | killed | killed | killed | killed | killed | a_rc_frame_end |  |
| 50 | REC | abort / overflow bits swapped in marker M1 | killed | survived | killed | killed | killed | survived |  |  |
| 51 | REC | frame_id not incremented | killed | killed | killed | killed | killed | survived |  |  |
| 52 | CORE | flush root always Lf (v1 class) | killed | killed | killed | killed | killed | killed | a_rc_frame_end |  |
| 53 | CORE | window B keeps the hi label after a union | killed | killed | killed | killed | killed | killed | a_rc_window_live |  |
| 54 | CORE | find also issued on the EOL pixel | survived | survived | survived | survived | survived | survived |  | yes |
