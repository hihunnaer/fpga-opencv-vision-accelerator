//      // verilator_coverage annotation
        // Lens-shading correction (stretch goal), between BLC and window #1.
        // Radial gain per CFA position p = {y[0], x[0]} (like BL):
        //   dx = x - CX, dy = y - CY            (signed)
        //   r2 = dx*dx + dy*dy                  (u23 for frames <= 2048x2048)
        //   g  = min(4095, 1024 + ((K[p] * r2) >> 16))     u2.10, K u12
        //   y  = min(4095, (x * g + 512) >> 10)
        // K = 0 (reset) or bypass -> g = 1024 -> y = x exactly (identity).
        // The module counts its own pixel position (frames always arrive complete,
        // frame_guard zero-fills aborted ones), wrapping at the shadowed WIDTH/HEIGHT.
        // 8 register stages, advance on ce; carries the drop flag.  4 multipliers.
        // (r2 and K are registered before the K*r2 multiply: without that stage the
        // square -> add -> 12x25 multiply path limited Fmax to 67-73 MHz; dx/dy are
        // registered before the squares for the same reason: counter + X_OFFSET -> subtract
        // -> multiply limited the 2 px/clk wrapper to 70-74 MHz.  K*r2 (12 x 25 bit) is split into two
        // registered partial products added in the next stage: the multiplier -> adder path limited the
        // 2 px/clk wrapper to 69.9 MHz, bug_log #38.)
        module lsc (
            input  logic        clk,
            input  logic        rst,
            input  logic        ce,
            input  logic [11:0] width,
            input  logic [11:0] height,
            input  logic [11:0] cx,
            input  logic [11:0] cy,
            input  logic [47:0] k,           // {K3, K2, K1, K0} by CFA position
            input  logic        bypass,
            input  logic [11:0] xoff,        // global x of local column 0 (2 px/clk stripes)
            input  logic        in_valid,
            input  logic [11:0] in_data,
            input  logic        in_drop,
            output logic        out_valid,
            output logic [11:0] out_data,
            output logic        out_drop
        );
            // ---------------- position counters ----------------
            logic [11:0] px, py;
 20998207     always_ff @(posedge clk) begin
 019974         if (rst) begin
 019974             px <= '0; py <= '0;
 2185414         end else if (ce && in_valid) begin
 054133             if (px == width - 12'd1) begin
 054133                 px <= '0;
 054133                 py <= (py == height - 12'd1) ? 12'd0 : py + 12'd1;
 2131281             end else begin
 2131281                 px <= px + 12'd1;
                    end
                end
            end
        
            logic [7:0] v;
 20998207     always_ff @(posedge clk) begin
 019974         if (rst)     v <= '0;
 2131932         else if (ce) v <= {v[6:0], in_valid};
            end
            assign out_valid = v[7];
        
            logic signed [12:0] dx0, dy0;
            // global column; X_OFFSET + WIDTH <= 4096 is required (documented), so 12 bits suffice
            /* verilator lint_off UNUSEDSIGNAL */
            logic [12:0] gx;
            /* verilator lint_on UNUSEDSIGNAL */
            assign gx  = {1'b0, px} + {1'b0, xoff};
            assign dx0 = $signed({1'b0, gx[11:0]}) - $signed({1'b0, cx});
            assign dy0 = $signed({1'b0, py}) - $signed({1'b0, cy});
        
            logic [11:0] d1, d2, d3, d2a;
            logic [24:0] r2a;
            logic [11:0] ka;
            logic        qa, ba;
            logic        q0, q1, q2, q3, q4;    // drop
            logic [11:0] d0;
            logic [1:0]  p0;
            logic        b0;
            logic [1:0]  p1;
            logic        b1, b2, bm;
            logic [11:0] dm;
            logic        qm;
            logic [29:0] kpl;                   // ka * r2a[17:0]
            logic [18:0] kph;                   // ka * r2a[24:18]
            logic [23:0] sx1, sy1;              // dx^2, dy^2 (<= 4095^2 < 2^24)
            logic [24:0] r2_1;
            /* verilator lint_off UNUSEDSIGNAL */
            logic [36:0] kr2;                   // [15:0] dropped by the >> 16
            /* verilator lint_on UNUSEDSIGNAL */
            logic [11:0] g3;
            logic [23:0] pr4;
        
            assign r2_1 = {1'b0, sx1} + {1'b0, sy1};
            // full-width signed squares (a self-determined $unsigned(dx0*dx0) would be only 13 bits wide)
            /* verilator lint_off UNUSEDSIGNAL */
            logic signed [25:0] sqx, sqy;         // [25:24] are always 0 (squares are < 2^24)
            /* verilator lint_on UNUSEDSIGNAL */
            logic signed [25:0] dxe, dye;
            logic signed [12:0] dxr, dyr;      // stage 0: registered dx, dy
            assign dxe = {{13{dxr[12]}}, dxr};
            assign dye = {{13{dyr[12]}}, dyr};
            assign sqx = dxe * dxe;
            assign sqy = dye * dye;
        
 18866074     function automatic [11:0] ksel(input logic [47:0] kk, input logic [1:0] p);
 18866074         case (p)
 18866074             2'd0:    ksel = kk[11:0];
%000000             2'd1:    ksel = kk[23:12];
%000000             2'd2:    ksel = kk[35:24];
%000000             default: ksel = kk[47:36];
                endcase
            endfunction
        
            /* verilator lint_off UNUSEDSIGNAL */
            logic [23:0] rnd;                    // [9:0] dropped by the >> 10
            /* verilator lint_on UNUSEDSIGNAL */
            assign rnd = pr4 + 24'd512;          // >> 10 below; > 4095 iff rnd[23:22] != 0
            logic [24:0] gsum;
            assign gsum = 25'd1024 + {4'd0, kr2[36:16]};
        
 20998207     always_ff @(posedge clk) begin
 2132133         if (ce) begin
                    // stage 0: dx, dy
 18866074             dxr <= dx0; dyr <= dy0;
 18866074             d0  <= in_data; q0 <= in_drop; p0 <= {py[0], px[0]}; b0 <= bypass;
                    // stage 1: squares
 18866074             sx1 <= sqx[23:0];               // 0 <= dx^2 <= 4095^2 < 2^24
 18866074             sy1 <= sqy[23:0];
 18866074             d1  <= d0; q1 <= q0; p1 <= p0; b1 <= b0;
                    // stage 2a: register r2 and K
 18866074             r2a <= r2_1;
 18866074             ka  <= ksel(k, p1);
 18866074             d2a <= d1; qa <= q1; ba <= b1;
                    // stage 2m: partial products of K * r2
 18866074             kpl <= {12'd0, r2a[17:0]} * {18'd0, ka};
 18866074             kph <= {12'd0, r2a[24:18]} * {7'd0, ka};
 18866074             dm  <= d2a; qm <= qa; bm <= ba;
                    // stage 2: K * r2 = kpl + (kph << 18)
 18866074             kr2 <= {7'd0, kpl} + {kph, 18'd0};
 18866074             d2  <= dm; q2 <= qm; b2 <= bm;
                    // stage 3: gain
 18866074             g3  <= (b2 || gsum > 25'd4095) ? (b2 ? 12'd1024 : 12'd4095) : gsum[11:0];
 18866074             d3  <= d2; q3 <= q2;
                    // stage 4: pixel * gain
 18866074             pr4 <= d3 * g3;
 18866074             q4  <= q3;
                    // stage 5: round + clamp
 18866074             out_data <= (rnd[23:22] != 2'b00) ? 12'd4095 : rnd[21:10];
 18866074             out_drop <= q4;
                end
            end
        endmodule
        
