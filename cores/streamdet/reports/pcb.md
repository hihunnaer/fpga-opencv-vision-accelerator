# PCB inspection

[Architecture, procedural data and training](../docs/pcb.md) · [selection protocol](pcb_selection.md) ·
[validation-selected model results](pcb_quality.md) · [Verilator regression](pcb_regression.md).

The 2-channel detector uses the v2.5a checkpoint and its matching ROMs. The training recipe uses seed 1.
The test set has been examined more than once over the history of this model. See the selection protocol
for the prior measurements and their limitations. Reproduce the validation and hardware checks with
`make data-pcb gen-pcb test-pcb`. The historical test-set evaluation has a separate one-shot guard.

![Simulated PCB detections](../docs/img/demo_pcb.png)
