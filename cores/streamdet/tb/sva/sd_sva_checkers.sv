// Assertion checkers (Verilator only) for the periphery modules (bound with `bind`, see
// sd_sva_binds.sv). Concurrent SVA restricted to what Verilator 5.020 supports:
// property / |-> / |=> / disable iff / $stable / $past -- no `##` sequences.

// Valid/ready stream stability: once valid is high it stays high with stable payload until
// ready; no unknown control after reset.
module sd_sva_stream #(parameter int W = 8, parameter string NAME = "stream") (
    input wire         clk,
    input wire         rst_n,
    input wire         valid,
    input wire         ready,
    input wire [W-1:0] data
);
    a_hold: assert property (@(posedge clk) disable iff (!rst_n)
        (valid && !ready) |=> valid)
        else $error("%s: valid dropped before ready", NAME);
    a_stable: assert property (@(posedge clk) disable iff (!rst_n)
        (valid && !ready) |=> $stable(data))
        else $error("%s: payload changed while stalled", NAME);
    a_known: assert property (@(posedge clk) disable iff (!rst_n)
        !$isunknown({valid, ready}))
        else $error("%s: X on valid/ready", NAME);
endmodule

// FIFO occupancy invariants.
module sd_sva_fifo #(parameter int DEPTH = 4, parameter int LW = 3) (
    input wire          clk,
    input wire          rst_n,
    input wire          s_valid,
    input wire          s_ready,
    input wire          m_valid,
    input wire          m_ready,
    input wire [LW-1:0] level
);
    a_le_depth: assert property (@(posedge clk) disable iff (!rst_n) level <= LW'(DEPTH))
        else $error("sd_fifo: level above DEPTH");
    a_empty: assert property (@(posedge clk) disable iff (!rst_n) (level == 0) |-> !m_valid)
        else $error("sd_fifo: m_valid while empty");
    a_nonempty: assert property (@(posedge clk) disable iff (!rst_n) (level != 0) |-> m_valid)
        else $error("sd_fifo: data held but m_valid low");
    a_full: assert property (@(posedge clk) disable iff (!rst_n) (level == LW'(DEPTH)) |-> !s_ready)
        else $error("sd_fifo: s_ready while full");
    a_count: assert property (@(posedge clk) disable iff (!rst_n)
        1'b1 |=> (level == $past(level) + LW'($past(s_valid && s_ready)) - LW'($past(m_valid && m_ready))))
        else $error("sd_fifo: level does not track push/pop");
endmodule

// sd_in_stage: emitted frames are complete (sof exactly every W*H pixels, eol every W).
module sd_sva_in_stage (
    input wire        clk,
    input wire        rst_n,
    input wire [10:0] cfg_w,
    input wire [10:0] cfg_h,
    input wire        m_valid,
    input wire        m_ready,
    input wire        m_sof,
    input wire        m_eol,
    input wire        fi_valid,
    input wire        fi_ready
);
    reg [10:0] c, r;
    always @(posedge clk) begin
        if (!rst_n) begin c <= 0; r <= 0; end
        else if (m_valid && m_ready) begin
            if (c == cfg_w - 1) begin c <= 0; r <= (r == cfg_h - 1) ? 11'd0 : r + 1; end
            else c <= c + 1;
        end
    end
    a_sof: assert property (@(posedge clk) disable iff (!rst_n)
        (m_valid && m_ready) |-> (m_sof == (r == 0 && c == 0)))
        else $error("sd_in_stage: sof not at (0,0)");
    a_eol: assert property (@(posedge clk) disable iff (!rst_n)
        (m_valid && m_ready) |-> (m_eol == (c == cfg_w - 1)))
        else $error("sd_in_stage: eol not at W-1");
    a_fi: assert property (@(posedge clk) disable iff (!rst_n) fi_valid |-> fi_ready)
        else $error("sd_in_stage: frame-info push into full FIFO");
endmodule

// AXI4-Lite slave response channels.
module sd_sva_axil (
    input wire        clk,
    input wire        rst_n,
    input wire        bvalid,
    input wire        bready,
    input wire        rvalid,
    input wire        rready,
    input wire [31:0] rdata
);
    a_b: assert property (@(posedge clk) disable iff (!rst_n) (bvalid && !bready) |=> bvalid)
        else $error("axil: bvalid dropped");
    a_r: assert property (@(posedge clk) disable iff (!rst_n) (rvalid && !rready) |=> rvalid)
        else $error("axil: rvalid dropped");
    a_rd: assert property (@(posedge clk) disable iff (!rst_n) (rvalid && !rready) |=> $stable(rdata))
        else $error("axil: rdata changed while stalled");
endmodule
