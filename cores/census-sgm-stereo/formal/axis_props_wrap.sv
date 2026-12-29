// axis_props: AXI4-Stream properties of the full sgm_top (D=4, PATHS=4, AW=5).
// All inputs (both AXI4-Stream ports and the AXI4-Lite port) are free; rst is
// assumed high in the first cycle only (it stays a free input afterwards).
// Internal skid-buffer signals are exposed via `connect -set` probes in the .sby.
//
//   (a) m_axis stall stability: tvalid && !tready && !rst at t  ->  tvalid at t+1
//       and tdata / tuser / tlast unchanged.
//   (c) skid occupancy never exceeds 2, m_axis_tvalid == (cnt != 0), no push into
//       a full skid (no output beat is ever dropped), s_axis_tready -> cnt != 2.
//   (d) m_axis_tvalid is low in the cycle after a reset.
//   (b) s_axis_tready has no combinational path from s_axis_tvalid: checked
//       structurally by run_formal.sh (yosys select on the flattened netlist).
//   STRICT_TUSER (informational, expected to FAIL): m_axis_tuser -> m_axis_tvalid.
module axis_props_wrap (
    input  wire        clk,
    input  wire        rst,
    input  wire [15:0] s_axis_tdata,
    input  wire        s_axis_tvalid,
    output wire        s_axis_tready,
    input  wire        s_axis_tuser,
    input  wire        s_axis_tlast,
    output wire [7:0]  m_axis_tdata,
    output wire        m_axis_tvalid,
    input  wire        m_axis_tready,
    output wire        m_axis_tuser,
    output wire        m_axis_tlast,
    input  wire [7:0]  s_axil_awaddr,
    input  wire        s_axil_awvalid,
    output wire        s_axil_awready,
    input  wire [31:0] s_axil_wdata,
    input  wire [3:0]  s_axil_wstrb,
    input  wire        s_axil_wvalid,
    output wire        s_axil_wready,
    output wire [1:0]  s_axil_bresp,
    output wire        s_axil_bvalid,
    input  wire        s_axil_bready,
    input  wire [7:0]  s_axil_araddr,
    input  wire        s_axil_arvalid,
    output wire        s_axil_arready,
    output wire [31:0] s_axil_rdata,
    output wire [1:0]  s_axil_rresp,
    output wire        s_axil_rvalid,
    input  wire        s_axil_rready
);
    sgm_top #(.D(4), .PATHS(4), .AW(5), .MIN_W(16), .WTA_REG_EVERY(2),
              .DIAG_MIN_REG_EVERY(0)) u_dut (
        .clk(clk), .rst(rst),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
        .m_axis_tuser(m_axis_tuser), .m_axis_tlast(m_axis_tlast),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready));

    // driven by `connect -set` in the .sby script
    wire [1:0] probe_cnt;    // u_dut.cnt
    wire       probe_push;   // u_dut.push
    wire [9:0] probe_push_d; // u_dut.push_d  {tuser, tlast, data} pushed into the skid
    wire [9:0] probe_e1;     // u_dut.e1      second skid entry
    wire [5:0] probe_p1;     // u_dut.p1      latched P1
    wire [5:0] probe_p2;     // u_dut.p2      latched P2
    wire [5:0] probe_rp1;    // u_dut.r_p1    register P1
    wire [5:0] probe_rp2;    // u_dut.r_p2    register P2

    // (e) scoreboard: an independent 2-deep reference FIFO fed by the same pushes and pops.
    // Every beat that enters the skid must leave it unchanged and in order (no drop, no
    // duplication, no corruption). Written separately from the RTL skid on purpose.
    reg [9:0] rq0 = 10'd0, rq1 = 10'd0;
    reg [1:0] rcnt = 2'd0;
    wire      rpop = m_axis_tvalid && m_axis_tready;
    always @(posedge clk) begin
        if (rst) rcnt <= 2'd0;
        else begin
            case ({probe_push, rpop})
                2'b10: begin
                    if (rcnt == 2'd0) rq0 <= probe_push_d; else rq1 <= probe_push_d;
                    rcnt <= rcnt + 2'd1;
                end
                2'b01: begin rq0 <= rq1; rcnt <= rcnt - 2'd1; end
                2'b11: begin
                    if (rcnt == 2'd1) rq0 <= probe_push_d;
                    else begin rq0 <= rq1; rq1 <= probe_push_d; end
                end
                default: ;
            endcase
        end
    end

    reg       init      = 1'b0;
    reg       past_rst  = 1'b0;
    reg       past_stall = 1'b0;
    reg [9:0] past_beat = 10'd0;
    always @(posedge clk) begin
        init       <= 1'b1;
        past_rst   <= rst;
        past_stall <= m_axis_tvalid && !m_axis_tready && !rst;
        past_beat  <= {m_axis_tuser, m_axis_tlast, m_axis_tdata};
    end

`ifdef FORMAL
    always @* if (!init) assume (rst);

    always @* if (init) begin
        // (a)
        if (past_stall) begin
            assert (m_axis_tvalid);
            assert ({m_axis_tuser, m_axis_tlast, m_axis_tdata} == past_beat);
        end
        // (c)
        assert (probe_cnt <= 2'd2);
        assert (m_axis_tvalid == (probe_cnt != 2'd0));
        assert (!(probe_push && probe_cnt == 2'd2 && !(m_axis_tvalid && m_axis_tready)));
        if (s_axis_tready) assert (probe_cnt != 2'd2);
        // (d)
        if (past_rst) assert (!m_axis_tvalid);
        // (e) data integrity through the skid buffer
        if (!past_rst) begin
            assert (rcnt == probe_cnt);
            if (rcnt != 2'd0) assert ({m_axis_tuser, m_axis_tlast, m_axis_tdata} == rq0);
            if (rcnt == 2'd2) assert (probe_e1 == rq1);
        end
        // (f) the P1/P2 clamps the bit-width proofs rely on (P2 <= 39, P1 <= 63)
        if (!past_rst) begin
            assert (probe_rp2 <= 6'd39);
            assert (probe_p2 <= 6'd39);
            assert (probe_rp1 <= 6'd63 && probe_p1 <= 6'd63);
        end
`ifdef COVER
        // non-vacuity of (a)/(c): a stalled beat and a full skid are reachable
        cover (probe_push);                                   // an output beat is produced
        cover (m_axis_tvalid && !m_axis_tready);              // back-pressure
        cover (past_stall && m_axis_tvalid && m_axis_tready); // stall, then accept
        cover (probe_cnt == 2'd2 && !m_axis_tready);          // skid full
`endif
`ifdef STRICT_TUSER
        if (!rst && !past_rst) assert (!m_axis_tuser || m_axis_tvalid);
`endif
    end
`endif
endmodule
