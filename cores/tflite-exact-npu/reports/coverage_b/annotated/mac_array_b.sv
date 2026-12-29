//      // verilator_coverage annotation
        // Variant B: weight-stationary 8 x COLS systolic MAC array (COLS = 8 by default) (same ports / contract as mac_array_a).
        //   PE(r,c): row r = input lane r, column c = output channel c.
        //   * activations flow EAST: lane r is skewed by r cycles (triangular input skew), then
        //     passes one register per column, so PE(r,c) sees an activation r+c cycles after it
        //     was sampled at the array input;
        //   * u8 x s8 product registered in every PE (timing rule 10);
        //   * partial sums flow SOUTH (s20): ps(r,c) <= ps(r-1,c) + prod(r,c);
        //   * output de-skew: column c delayed 7-c cycles, so all 8 psums of one pixel emerge
        //     together, LAT = 16 cycles after the activation was sampled
        //     (r+c east/skew + 1 product + (r+1) psum rows, + 7-c de-skew = 16 for every PE).
        //   COLS sweep: with COLS columns the de-skew is COLS-1-c, so LAT = 8 + COLS (12 / 16 / 24).
        //
        // Weight double buffering that follows the wavefront: every PE has an active and a shadow
        // weight byte. The swap pulse and the shadow-row writes (valid, row, data) travel on one shared
        // diagonal control chain; PE(r,c) uses tap k = r+c of it, i.e. exactly the delay of its own
        // activations. Every PE therefore sees the same ordered event stream as Variant A sees at its
        // input, time-shifted by r+c cycles:
        //   - the activation that shares the swap edge still uses the OLD weights in every PE, the
        //     first activation of the new tile reaches PE(r,c) exactly when PE(r,c) has switched;
        //   - a shadow write on the same edge as the swap is not seen by that swap (non-blocking);
        //   - a shadow write of tile k+2 can never overwrite PE(r,c)'s shadow before PE(r,c) has
        //     consumed the swap of tile k+1 (both are delayed identically).
        // Every register is gated by the global clock enable ce; control chains are reset.
        module mac_array_b #(
            parameter int LAT  = 16,
            parameter int COLS = 8,     // output-channel columns (design-space sweep: 4 / 8 / 16); LAT = 8 + COLS
            // columns c >= DSP_COLS multiply in LUTs: the LFE5U-85F has 156 MULT18X18D and COLS = 16 would
            // need 128 (array) + 64 (PPU) + 1; with DSP_COLS = 8 the array uses 64 DSPs for every COLS >= 8
            parameter int DSP_COLS = 8
        ) (
            input  logic         clk,
            input  logic         rst,
            input  logic         ce,
            input  logic         act_valid,
            input  logic [63:0]  act_in,
            input  logic         wl_valid,
            input  logic [2:0]   wl_row,
            input  logic [COLS*8-1:0]  wl_data,
            input  logic         w_swap,
            output logic         psum_valid,
            output logic [COLS*20-1:0] psum_out,
            output logic [COLS*8-1:0]  pe_active
        );
            localparam int NPE = 8 * COLS;          // PE index i = r*COLS + c
            localparam int NT  = COLS + 6;          // highest control tap r+c
            localparam int NDS = COLS * (COLS - 1) / 2;   // de-skew registers
            // per-PE state
            logic [NPE*8-1:0]  w_act;     // [i*8 +: 8]
            logic [NPE*8-1:0]  w_sh;      // [i*8 +: 8]
            logic [NPE*17-1:0] prod;      // [i*17 +: 17]
            logic [NPE*20-1:0] ps;        // [i*20 +: 20]
            logic [NPE*8-1:0]  a_pe;      // activation visible at PE(r,c) (wire view)
            // activation registers
            logic [223:0]  sk;        // row skew: row r stage k at (r*(r-1)/2 + k)*8
            logic [8*(COLS-1)*8-1:0] a_reg;   // east registers: (r*(COLS-1) + c-1)*8 for c = 1..COLS-1
            // output de-skew: column c stage k at (c*(COLS-1) - c*(c-1)/2 + k)*20, k < COLS-1-c
            logic [NDS*20-1:0] dsk;
            // shared diagonal control chain: tap k = input delayed k cycles (tap 0 = input)
            logic [LAT:1]  vch;       // act_valid
            logic [NT:1]   sch;       // w_swap
            logic [NT:1]   wvch;      // wl_valid
            logic [NT*3-1:0] wrch;    // wl_row,  tap k at (k-1)*3
            /* verilator lint_off UNUSEDSIGNAL */
            // byte c of tap k is only consumed for k in [c, c+7]; the unused high-tap low bytes are
            // removed by synthesis (no fanout)
            logic [NT*COLS*8-1:0] wdch;   // wl_data, tap k at (k-1)*COLS*8
            /* verilator lint_on UNUSEDSIGNAL */
            // per-PE tap views
            logic [NPE-1:0]    pe_sw, pe_wv;
            logic [NPE*3-1:0]  pe_wr;
            logic [NPE*8-1:0]  pe_wd;
        
            // u8 x s8 -> s17 as a balanced tree of shifted partial products (3 adder levels).
            // Only elaborated into logic when COLS > DSP_COLS (COLS = 16); excluded from the default
            // build's line coverage, exercised by the COLS = 16 regression (reports/cols_sweep.md).
            /* verilator coverage_off */
            function automatic logic [16:0] lutmul(input logic [7:0] a, input logic [7:0] w);
                logic [16:0] p0, p1, p2, p3, p4, p5, p6, p7, s0, s1, s2, s3;
                logic [16:0] ws;
                ws = {{9{w[7]}}, w};
                p0 = a[0] ? ws        : 17'd0;  p1 = a[1] ? (ws << 1) : 17'd0;
                p2 = a[2] ? (ws << 2) : 17'd0;  p3 = a[3] ? (ws << 3) : 17'd0;
                p4 = a[4] ? (ws << 4) : 17'd0;  p5 = a[5] ? (ws << 5) : 17'd0;
                p6 = a[6] ? (ws << 6) : 17'd0;  p7 = a[7] ? (ws << 7) : 17'd0;
                s0 = p0 + p1; s1 = p2 + p3; s2 = p4 + p5; s3 = p6 + p7;
                lutmul = (s0 + s1) + (s2 + s3);
            endfunction
            /* verilator coverage_on */
        
        `ifndef SYNTHESIS
 000003     initial begin
 000003         if (LAT != 8 + COLS) $fatal(1, "mac_array_b: LAT must be 8 + COLS");
            end
        `endif
        
            // ---------------------------------------------------------------- control chain
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             vch  <= '0;
 000066             sch  <= '0;
 000066             wvch <= '0;
 000528         end else if (ce) begin
 10627298             vch  <= {vch[LAT-1:1], act_valid};
 10627298             sch  <= {sch[NT-1:1], w_swap};
 10627298             wvch <= {wvch[NT-1:1], wl_valid};
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             wrch <= {wrch[NT*3-4:0], wl_row};
 10627364             wdch <= {wdch[(NT-1)*COLS*8-1:0], wl_data};
                end
            end
        
            genvar r, c, k;
            generate
 85018912         for (r = 0; r < 8; r = r + 1) begin : g_row
                    // ---------------- triangular input skew (row r: r registers)
                    for (k = 0; k < r; k = k + 1) begin : g_sk
                        if (k == 0) begin : g_s0
 74395244                     always_ff @(posedge clk) begin
 003696                         if (ce) sk[(r*(r-1)/2)*8 +: 8] <= act_in[r*8 +: 8];
                            end
                        end else begin : g_sk1
 223185732                     always_ff @(posedge clk) begin
 011088                         if (ce) sk[(r*(r-1)/2 + k)*8 +: 8] <= sk[(r*(r-1)/2 + k - 1)*8 +: 8];
                            end
                        end
                    end
 85018912             for (c = 0; c < COLS; c = c + 1) begin : g_pe
                        // ---------------- activation seen by PE(r,c)
                        if (c == 0) begin : g_a0
                            if (r == 0) begin : g_nosk
                                assign a_pe[(r*COLS+c)*8 +: 8] = act_in[r*8 +: 8];
                            end else begin : g_skout
                                assign a_pe[(r*COLS+c)*8 +: 8] = sk[(r*(r-1)/2 + r - 1)*8 +: 8];
                            end
                        end else begin : g_east
 595161952                     always_ff @(posedge clk) begin
 029568                         if (ce) a_reg[(r*(COLS-1) + c - 1)*8 +: 8] <= a_pe[(r*COLS+c-1)*8 +: 8];
                            end
                            assign a_pe[(r*COLS+c)*8 +: 8] = a_reg[(r*(COLS-1) + c - 1)*8 +: 8];
                        end
                        // ---------------- control taps (k = r+c)
                        if (r + c == 0) begin : g_t0
                            assign pe_sw[r*COLS+c]           = w_swap;
                            assign pe_wv[r*COLS+c]           = wl_valid;
                            assign pe_wr[(r*COLS+c)*3 +: 3]  = wl_row;
                            assign pe_wd[(r*COLS+c)*8 +: 8]  = wl_data[c*8 +: 8];
                        end else begin : g_tk
                            assign pe_sw[r*COLS+c]           = sch[r+c];
                            assign pe_wv[r*COLS+c]           = wvch[r+c];
                            assign pe_wr[(r*COLS+c)*3 +: 3]  = wrch[(r+c-1)*3 +: 3];
                            assign pe_wd[(r*COLS+c)*8 +: 8]  = wdch[(r+c-1)*COLS*8 + c*8 +: 8];
                        end
                        // ---------------- weights (shadow/active) and registered product
 680185088                 always_ff @(posedge clk) begin
 033792                     if (ce) begin
 12297152                         if (pe_sw[r*COLS+c]) w_act[(r*COLS+c)*8 +: 8] <= w_sh[(r*COLS+c)*8 +: 8];
 12297152                         if (pe_wv[r*COLS+c] && (pe_wr[(r*COLS+c)*3 +: 3] == r[2:0]))
 12297152                             w_sh[(r*COLS+c)*8 +: 8] <= pe_wd[(r*COLS+c)*8 +: 8];
                            end
                        end
                        if (c < DSP_COLS) begin : g_mdsp
 680185088                     always_ff @(posedge clk) begin
 033792                         if (ce) prod[(r*COLS+c)*17 +: 17] <= $signed({1'b0, a_pe[(r*COLS+c)*8 +: 8]}) *
 680151296                                                              $signed(w_act[(r*COLS+c)*8 +: 8]);
                            end
                        end else begin : g_mlut
                            // LUT multiplier (shift-add tree, no $mul cell -> no MULT18X18D), same product
                            always_ff @(posedge clk) begin
                                if (ce) prod[(r*COLS+c)*17 +: 17] <= lutmul(a_pe[(r*COLS+c)*8 +: 8], w_act[(r*COLS+c)*8 +: 8]);
                            end
                        end
                        // ---------------- partial sum flowing south
                        if (r == 0) begin : g_ps0
 85023136                     always_ff @(posedge clk) begin
 004224                         if (ce) ps[(r*COLS+c)*20 +: 20] <= {{3{prod[(r*COLS+c)*17+16]}}, prod[(r*COLS+c)*17 +: 17]};
                            end
                        end else begin : g_psr
 595161952                     always_ff @(posedge clk) begin
 029568                         if (ce) ps[(r*COLS+c)*20 +: 20] <= ps[((r-1)*COLS+c)*20 +: 20] +
 595132384                                                         {{3{prod[(r*COLS+c)*17+16]}}, prod[(r*COLS+c)*17 +: 17]};
                            end
                        end
                        assign pe_active[r*COLS+c] = vch[r+c+1];
                    end
                end
                // ---------------- output de-skew (column c: 7-c registers)
                for (c = 0; c < COLS; c = c + 1) begin : g_dsk
                    for (k = 0; k < COLS - 1 - c; k = k + 1) begin : g_st
                        if (k == 0) begin : g_d0
 74395244                     always_ff @(posedge clk) begin
 003696                         if (ce) dsk[(c*(COLS-1) - c*(c-1)/2)*20 +: 20] <= ps[(7*COLS+c)*20 +: 20];
                            end
                        end else begin : g_d1
 223185732                     always_ff @(posedge clk) begin
 011088                         if (ce) dsk[(c*(COLS-1) - c*(c-1)/2 + k)*20 +: 20] <= dsk[(c*(COLS-1) - c*(c-1)/2 + k - 1)*20 +: 20];
                            end
                        end
                    end
                    if (c == COLS - 1) begin : g_last
                        assign psum_out[c*20 +: 20] = ps[(7*COLS+c)*20 +: 20];
                    end else begin : g_out
                        assign psum_out[c*20 +: 20] = dsk[(c*(COLS-1) - c*(c-1)/2 + COLS - 2 - c)*20 +: 20];
                    end
                end
            endgenerate
        
            assign psum_valid = vch[LAT];
        endmodule
        
