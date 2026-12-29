// EOF scanner: walks labels 1..n, emits roots with area >= MIN_AREA as 5-beat records,
// clears MT/FT entries as it goes, then emits the 2-beat EOF marker (docs/spec.md 1.1, 3.5).
module eof_scanner #(
    parameter int LW = 12,     // label width
    parameter int XB = 10,     // coordinate width
    parameter int FW = 121     // feature word width
) (
    input  logic          clk,
    input  logic          rst,
    input  logic          start,        // 1-cycle pulse
    input  logic [LW-1:0] n_labels,     // labels allocated (1..n)
    input  logic          discard,      // overflow or abort: emit no records
    input  logic          flag_ovf,
    input  logic          flag_abort,
    input  logic [20:0]   min_area,
    // MT / FT ports (muxed by cca_core while busy)
    output logic          mt_re,
    output logic [LW-1:0] mt_ra,
    input  logic [LW-1:0] mt_q,
    output logic          mt_we,
    output logic [LW-1:0] mt_wa,
    output logic          ft_re,
    output logic [LW-1:0] ft_ra,
    input  logic [FW-1:0] ft_q,
    output logic          ft_we,
    output logic [LW-1:0] ft_wa,
    // record stream
    output logic          r_valid,
    output logic [31:0]   r_data,
    output logic          r_last,
    input  logic          r_ready,
    output logic          busy,
    output logic          done,         // 1-cycle pulse after marker accepted
    output logic [15:0]   blob_count,
    output logic [7:0]    frame_id
`ifdef FORMAL
    // formal-only observation ports; no functional effect
    ,output logic [2:0]    f_st
    ,output logic          f_emit
    ,output logic [LW-1:0] f_l, f_n
    ,output logic          f_disc
`endif
);
    localparam int AB = 2 * XB + 1;
    localparam int SB = 3 * XB;
    localparam int O_SY = 0;
    localparam int O_SX = SB;
    localparam int O_YMAX = 2 * SB;
    localparam int O_YMIN = 2 * SB + XB;
    localparam int O_XMAX = 2 * SB + 2 * XB;
    localparam int O_XMIN = 2 * SB + 3 * XB;
    localparam int O_AREA = 2 * SB + 4 * XB;

    localparam logic [2:0] SC_IDLE = 3'd0, SC_CHK = 3'd1, SC_EMIT = 3'd2, SC_M0 = 3'd3, SC_M1 = 3'd4, SC_DEC = 3'd5;
    logic [2:0]    st;
    logic [LW-1:0] l, n;
    logic [2:0]    beat;
    logic          disc, f_ovf, f_abort;
    logic [FW-1:0] feat;      // FT word of label l, registered in SC_CHK (no RAM->decision path)
    logic [LW-1:0] q_mt;      // MT word of label l, registered in SC_CHK

    wire [AB-1:0] q_area = feat[O_AREA +: AB];
    wire emit = !disc && (q_mt == l) && ({{(32-AB){1'b0}}, q_area} >= {11'd0, min_area});
    // prefetch label l+1 in SC_DEC whether or not l is emitted (its data waits in the RAM output
    // register, which only reloads on a read): no r_ready/emit dependency in the RAM address path
    wire next_rd = (st == SC_DEC) && (l != n);

    wire [XB-1:0] f_xmin = feat[O_XMIN +: XB];
    wire [XB-1:0] f_xmax = feat[O_XMAX +: XB];
    wire [XB-1:0] f_ymin = feat[O_YMIN +: XB];
    wire [XB-1:0] f_ymax = feat[O_YMAX +: XB];
    // width/height can equal MAX_W (=2^XB) -> compute in XB+1 bits
    wire [XB:0]   f_w1 = {1'b0, f_xmax} - {1'b0, f_xmin} + 1'b1;
    wire [XB:0]   f_h1 = {1'b0, f_ymax} - {1'b0, f_ymin} + 1'b1;

    // MT/FT port drive
    always_comb begin
        mt_re = 1'b0; ft_re = 1'b0; mt_ra = l; ft_ra = l;
        mt_we = 1'b0; ft_we = 1'b0; mt_wa = l; ft_wa = l;
        if (st == SC_IDLE && start && n_labels != '0) begin
            mt_re = 1'b1; ft_re = 1'b1; mt_ra = {{(LW-1){1'b0}}, 1'b1}; ft_ra = {{(LW-1){1'b0}}, 1'b1};
        end else if (st == SC_CHK) begin
            mt_we = 1'b1; ft_we = 1'b1;            // clear MT[l], FT[l] (data already captured)
        end else if (next_rd) begin
            mt_re = 1'b1; ft_re = 1'b1; mt_ra = l + 1'b1; ft_ra = l + 1'b1;
        end
    end

    always_comb begin
        r_valid = 1'b0; r_last = 1'b0; r_data = 32'd0;
        case (st)
            SC_EMIT: begin
                r_valid = 1'b1;
                case (beat)
                    3'd0: r_data = {{(16-XB){1'b0}}, f_ymin, {(16-XB){1'b0}}, f_xmin};
                    3'd1: r_data = {{(15-XB){1'b0}}, f_h1, {(15-XB){1'b0}}, f_w1};
                    3'd2: r_data = {{(32-AB){1'b0}}, feat[O_AREA +: AB]};
                    3'd3: r_data = {{(32-SB){1'b0}}, feat[O_SX +: SB]};
                    default: r_data = {{(32-SB){1'b0}}, feat[O_SY +: SB]};
                endcase
            end
            SC_M0: begin
                r_valid = 1'b1;
                r_data = {8'hEF, frame_id, blob_count};
            end
            SC_M1: begin
                r_valid = 1'b1; r_last = 1'b1;
                r_data = {{(16-LW){1'b0}}, n, 14'd0, f_abort, f_ovf};
            end
            default: ;
        endcase
    end

    assign busy = (st != SC_IDLE);

    always_ff @(posedge clk) begin
        done <= 1'b0;
        if (rst) begin
            st <= SC_IDLE; l <= '0; n <= '0; beat <= '0; disc <= 1'b0; f_ovf <= 1'b0; f_abort <= 1'b0;
            feat <= '0; q_mt <= '0; blob_count <= '0; frame_id <= '0;
        end else begin
            case (st)
                SC_IDLE: if (start) begin
                    n <= n_labels; disc <= discard; f_ovf <= flag_ovf; f_abort <= flag_abort;
                    blob_count <= '0;
                    l <= {{(LW-1){1'b0}}, 1'b1};
                    st <= (n_labels == '0) ? SC_M0 : SC_CHK;
                end
                SC_CHK: begin
                    feat <= ft_q; q_mt <= mt_q; st <= SC_DEC;
                end
                SC_DEC: begin
                    if (emit) begin
                        beat <= 3'd0; st <= SC_EMIT;
                        blob_count <= blob_count + 1'b1;
                    end else if (l == n) begin
                        st <= SC_M0;
                    end else begin
                        l <= l + 1'b1; st <= SC_CHK;
                    end
                end
                SC_EMIT: if (r_ready) begin
                    if (beat == 3'd4) begin
                        if (l == n) st <= SC_M0;
                        else begin l <= l + 1'b1; st <= SC_CHK; end
                    end else beat <= beat + 1'b1;
                end
                SC_M0: if (r_ready) st <= SC_M1;
                SC_M1: if (r_ready) begin
                    st <= SC_IDLE; done <= 1'b1; frame_id <= frame_id + 1'b1;
                end
                /* verilator coverage_off */
                default: st <= SC_IDLE;   // unreachable
                /* verilator coverage_on */
            endcase
        end
    end

`ifdef FORMAL
    assign f_st = st; assign f_emit = emit; assign f_l = l; assign f_n = n; assign f_disc = disc;
`endif
endmodule
