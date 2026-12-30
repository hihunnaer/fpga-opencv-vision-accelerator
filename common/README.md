# Shared RTL source sets

Run `python common/namespace.py --out build/example camera-isp-3a jpeg-exact` from the root. Each output directory retains the source filenames and include subdirectories. The scripts prefix conflicting `axil_regs`, `frame_guard`, `pnr_wrapper` and `sdp_ram` identifiers. The dToF CCL timing wrapper is prefixed separately. Equivalent spellings do not guarantee equivalent parameters, reset behavior or state machines, so these implementations stay independent.

The rewriter covers the current SystemVerilog source style. It is a small token filter. Escaped identifiers, generated module names, token pasting and stringified identifiers require review when adding cores. Build into an empty directory after removing sources. The root tests scan staged top-level source files for duplicate modules. Generated variants under subdirectories must be selected explicitly.

[Inspection](../pipelines/inspection/) uses the original two-entry [register slice](../cores/ccl-blob-dv/rtl/axis_skid.sv) with SOF, EOL and gray bytes packed together. [The narrow Verilator rule](morph.vlt) applies only to the coupled ready/valid assignment in the morphology stage. The [system report](../docs/platform.md) documents the stream and packet boundaries.
