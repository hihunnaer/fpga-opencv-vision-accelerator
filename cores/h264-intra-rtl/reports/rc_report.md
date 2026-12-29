# Rate control (Stretch 4)

Golden encoder with `golden/ratecontrol.py` (bit-exact with `rtl/h264_rc.sv`; the system gate scenarios `rc_*` check that the RTL bytes are identical under back-pressure).

176x144, 60 pictures, QP_init 30, scene cut at 30, noise pictures 45-47.

| target bytes | mean bytes (all) | mean bytes (pictures 10-29) | QP range |
|---|---|---|---|
| 1500 | 2205 | 1359 | 30-45 |
| 3000 | 3761 | 2705 | 26-37 |
| 6000 | 6688 | 5501 | 17-30 |

![rate control](rc_report.png)

The controller is deliberately simple (integer thresholds, dead band 7/8..9/8, steps of 1-3 QP, two-picture lag): it converges to the target within a few pictures and recovers from the scene cut and the noise burst, but it is not a VBV-constrained CBR controller (no buffer model, no MB-level QP).
