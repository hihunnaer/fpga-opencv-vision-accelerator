#!/usr/bin/env bash
# Exercise both head variants before and after generic logic synthesis.
set -euo pipefail
cd "$(dirname "$0")/.."
dir=build/requant
mkdir -p "$dir"
rtl=rtl/sd_conv_requant.sv
for variant in main nano; do
    width=33 low=17 shift=0
    defs=()
    if [[ $variant == nano ]]; then
        width=17 low=16 shift=15
        defs=(-DNANO)
    fi
    base="$dir/$variant"
    setup="read_verilog -sv $rtl; chparam -set ACCW $width -set LOW $low -set SHIFT $shift -set OUT_KIND 1 sd_conv_requant"
    # Arbitrary R4 input proves all lower- and upper-bound cases in R5.
    yosys -q -l "$base.sat.log" -p "
        $setup
        proc
        select -assert-count 1 sd_conv_requant/v
        expose -input sd_conv_requant/v
        read_verilog -sv tb/requant/fv_head_clamp.sv
        chparam -set ACCW $width fv_head_clamp
        prep -top fv_head_clamp -flatten
        sat -verify -seq 2 -prove-skip 1 -prove ok 1"
    echo "$variant: saturation SAT proof passed"

    yosys -q -l "$base.synth.log" -p "
        $setup
        synth -top sd_conv_requant -noabc
        check -assert
        write_verilog -noattr $base.v"
    iverilog -g2012 "${defs[@]}" -s tb_head -o "$base.rtl" "$rtl" tb/requant/tb_head.sv
    echo "$variant: RTL"
    vvp "$base.rtl"
    iverilog -g2012 "${defs[@]}" -DNETLIST -s tb_head -o "$base.gate" "$base.v" tb/requant/tb_head.sv
    echo "$variant: generic gate netlist"
    vvp "$base.gate"
done

# Word-level netlist keeps the complete 14 x 131072 case sweep tractable.
if [[ ${1:-} == --exhaustive ]]; then
    yosys -q -l "$dir/nano.proc.log" -p "
        read_verilog -sv $rtl
        chparam -set ACCW 17 -set LOW 16 -set SHIFT 15 -set OUT_KIND 1 sd_conv_requant
        prep -top sd_conv_requant
        write_verilog -noattr $dir/nano.proc.v"
    iverilog -g2012 -DNANO -DNETLIST -s tb_head -o "$dir/nano.proc" "$dir/nano.proc.v" tb/requant/tb_head.sv
    echo "nano: 14 q-ROM entries x 131072 accumulators, Yosys word-level netlist"
    vvp "$dir/nano.proc" +exhaustive
fi
