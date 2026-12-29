#!/usr/bin/env python3
import json, re, sys
log, out = sys.argv[1], sys.argv[2]
txt = open(log).read()
stat = txt[txt.rfind("Printing statistics"):]
cells = dict((m.group(2), int(m.group(1))) for m in re.finditer(r"^\s+(\d+)\s+(\S+)$", stat, re.M))
if not cells:
    cells = dict((m.group(1), int(m.group(2))) for m in re.finditer(r"^\s+(\S+)\s+(\d+)$", stat, re.M))
rep = dict(LUT4=cells.get("LUT4", 0), FF=sum(v for k, v in cells.items() if k.startswith("TRELLIS_FF")),
           EBR=cells.get("DP16KD", 0), DSP=cells.get("MULT18X18D", 0), DPR16X4=cells.get("TRELLIS_DPR16X4", 0),
           CCU2C=cells.get("CCU2C", 0), PFUMX=cells.get("PFUMX", 0), L6MUX21=cells.get("L6MUX21", 0))
json.dump(dict(rep, all_cells=cells), open(out, "w"), indent=1)
print(rep)
