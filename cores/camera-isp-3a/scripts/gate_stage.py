"""Record a make stage's exit status as gate 'stage_<name>' (review round 2, N4):
summary.py fails if any stage failed, even one that writes no gate of its own."""
import sys
from gate import write_gate
name, rc = sys.argv[1], int(sys.argv[2])
write_gate(f"stage_{name}", rc == 0, dict(exit_code=rc), f"make {name} exit {rc}")
