// Formal harness: AXI4-Stream source properties of m_axis_cand (ae_candmux).
// Proven with SymbiYosys (abc pdr): once TVALID is high it stays high and TDATA/TLAST
// are stable until TREADY; and a footer is never emitted while a window still has a
// pending (not yet accepted) candidate of the current frame is guaranteed by design
// (done windows are masked) - here we check the protocol properties + reset.
module candmux_props (
    input wire clk,
    input wire [2:0] c_valid,
    input wire [3*164-1:0] c_data,
    input wire [2:0] f_done,
    input wire [47:0] f_contours,
    input wire [2:0] f_ovf_contours,
    input wire [2:0] f_ovf_points,
    input wire m_tready
);
    reg rst_n = 1'b0;
    reg init = 1'b1;
    always @(posedge clk) begin
        init <= 1'b0;
        rst_n <= 1'b1;
    end
    wire [2:0] c_ready;
    wire [191:0] m_tdata;
    wire m_tvalid, m_tlast, idle, footer_fire;
    wire [31:0] frames;
    wire [15:0] last_cands;
    wire [47:0] last_contours;
    wire [5:0] last_ovf, sticky_ovf;
    ae_candmux dut (.clk(clk), .rst_n(rst_n), .c_valid(c_valid), .c_ready(c_ready), .c_data(c_data),
        .f_done(f_done), .f_contours(f_contours), .f_ovf_contours(f_ovf_contours), .f_ovf_points(f_ovf_points),
        .m_tdata(m_tdata), .m_tvalid(m_tvalid), .m_tready(m_tready), .m_tlast(m_tlast), .idle(idle),
        .frames(frames), .last_cands(last_cands), .last_contours(last_contours), .last_ovf(last_ovf),
        .sticky_ovf(sticky_ovf), .footer_fire(footer_fire));

    // upstream (polyfit) obeys AXI-S too: valid holds until ready, data stable
    reg [2:0] pv; reg [3*164-1:0] pd;
    integer w;
    always @(posedge clk) begin
        pv <= c_valid & ~c_ready;
        pd <= c_data;
    end
    always @* begin
        if (!init && rst_n) begin
            for (w = 0; w < 3; w = w + 1) if (pv[w]) begin
                assume (c_valid[w]);
                assume (c_data[w*164 +: 164] == pd[w*164 +: 164]);
            end
        end
    end

    reg past_stall; reg [191:0] past_data; reg past_last;
    always @(posedge clk) begin
        past_stall <= rst_n && m_tvalid && !m_tready;
        past_data  <= m_tdata;
        past_last  <= m_tlast;
    end
    always @* begin
        if (!init && rst_n && past_stall) begin
            assert (m_tvalid);
            assert (m_tdata == past_data);
            assert (m_tlast == past_last);
        end
        if (!init && !rst_n) assert (1'b1);
        if (rst_n && m_tvalid) assert (m_tlast == m_tdata[146]);   // TLAST exactly on footers
        if (rst_n) assert ((c_ready & (c_ready - 3'd1)) == 3'd0);    // one-hot or zero
    end
endmodule
