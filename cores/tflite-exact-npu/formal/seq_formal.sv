// Formal harness for rtl/sequencer.sv: the sequencer never issues an out-of-range SRAM address.
// Reduced parameters: one compiler-legal descriptor (anyconst), H, W <= 5, Cin, Cout <= 12,
// w_base / p_base arbitrary. The image loader, result path and write-back handshakes are
// free inputs (anyseq), i.e. the property must hold for ANY environment timing.
//   S1 ASRAM source read  : src_raddr < source tensor size (H*W*CGi; FC: CGi; packed conv1: 2*Ho*Wo)
//   S2 ASRAM dest write   : act_dst_addr / pool_dst_addr < Ho*Wo*CGo (non-RESULT layers)
//   S3 WSRAM read         : w_base <= ws_raddr < w_base + NT*KT*8
//   S4 PSRAM read         : p_base <= ps_raddr < p_base + NT*8
//   S5 ACC address        : act_acc_addr < Ho*Wo (one chunk; Ho*Wo <= 25 here)
//   S6 DESC read          : desc_raddr < num_layers (= 1)
module seq_formal (input logic clk);
    (* anyconst *) logic [127:0] d;
    (* anyseq *)   logic ce, oneshot, run, img_started, img_done, res_done, wr_last;
    logic rst;
    logic past_valid = 1'b0;
    always_ff @(posedge clk) past_valid <= 1'b1;
    assign rst = !past_valid;

    // ---- descriptor fields (docs/spec.md section 3)
    logic [3:0]  op;   assign op   = d[3:0];
    logic        pad;  assign pad  = d[4];
    logic        sb;   assign sb   = d[6];
    logic [1:0]  dst;  assign dst  = d[8:7];
    logic        pk;   assign pk   = d[10];
    logic [7:0]  H;    assign H    = d[23:16];
    logic [7:0]  W;    assign W    = d[31:24];
    logic [11:0] Cin;  assign Cin  = d[43:32];
    logic [11:0] Cout; assign Cout = d[55:44];
    logic [11:0] wb;   assign wb   = d[83:72];
    logic [6:0]  pb;   assign pb   = d[90:84];
    logic [4:0]  ncls; assign ncls = d[96:92];

    // geometry
    logic [7:0] Ho, Wo;
    logic [8:0] CGi, CGo, NT, KT;
    always_comb begin
        CGi = (Cin + 12'd7) >> 3;
        CGo = (Cout + 12'd7) >> 3;
        NT  = CGo;
        Ho = H; Wo = W;
        if (op == 4'd1) begin Ho = H >> 1; Wo = W >> 1; end
        else if (op == 4'd0 && !pad) begin Ho = H - 8'd2; Wo = W - 8'd2; end
        else if (op == 4'd2) begin Ho = 8'd1; Wo = 8'd1; end
        KT = (op == 4'd2 || pk) ? CGi : 9 * CGi;
    end

    // compiler-legal descriptors only (compiler/emit.py checks), reduced sizes
    always_comb begin
        assume (op <= 4'd2);
        assume (H >= 1 && H <= 5 && W >= 1 && W <= 5);
        assume (Cin >= 1 && Cin <= 12 && Cout >= 1 && Cout <= 12);
        assume (dst != {1'b0, sb});                       // src != dst bank
        assume (d[15:11] == 0 && d[9] == (op == 4'd2) && d[127:97] == 0);
        if (op == 4'd0 && !pad) assume (H >= 3 && W >= 3);
        if (op == 4'd1) assume (H >= 2 && W >= 2 && Cout == Cin && dst != 2'd2);
        if (op == 4'd2) assume (H == 1 && W == 1);
        if (op != 4'd2) assume (dst != 2'd2);
        if (dst == 2'd2) assume (Cout <= 16 && ncls == Cout[4:0]); else assume (ncls == 0);
        if (pk) assume (op == 4'd0 && Cin == 12'd9 && sb == 1'b0);
        else assume (d[10] == 1'b0);
        assume (dst <= 2'd2);
        assume ({1'b0, wb} + NT * KT * 8 <= 13'd4096);
        assume ({1'b0, pb} + NT * 8 <= 8'd128);
    end

    logic busy, done_pulse, desc_re, ws_re, ps_re, src_re, src_bank;
    logic [3:0] desc_raddr;
    logic [11:0] ws_raddr; logic [2:0] ws_row; logic [6:0] ps_raddr; logic [2:0] ps_lane;
    logic [10:0] src_raddr, act_dst_addr, pool_dst_addr;
    logic act_issue, act_zero, act_first, act_last, act_blast, w_swap_issue;
    logic [9:0] act_acc_addr;
    logic pool_issue, pool_first, pool_last, pool_blast;
    logic [1:0] dst_sel; logic rmode; logic [7:0] zp_out, act_min; logic [4:0] n_classes;
    logic img_active, img_packed, img_pad; logic [7:0] img_h, img_w;
    logic res_start;
    logic [31:0] p0, p1, p2, p3, p4, ic; logic [511:0] pl; logic [3:0] dbg_layer; logic dbg_tile0;

    sequencer dut (
        .clk(clk), .rst(rst), .ce(ce), .run(1'b0), .oneshot(oneshot), .num_layers(5'd1),
        .busy(busy), .done_pulse(done_pulse), .desc_re(desc_re), .desc_raddr(desc_raddr), .desc_rdata(d),
        .ws_re(ws_re), .ws_raddr(ws_raddr), .ws_row(ws_row), .ps_re(ps_re), .ps_raddr(ps_raddr), .ps_lane(ps_lane),
        .src_re(src_re), .src_raddr(src_raddr), .src_bank(src_bank),
        .act_issue(act_issue), .act_zero(act_zero), .act_first(act_first), .act_last(act_last),
        .act_blast(act_blast), .act_acc_addr(act_acc_addr), .act_dst_addr(act_dst_addr), .w_swap_issue(w_swap_issue),
        .pool_issue(pool_issue), .pool_first(pool_first), .pool_last(pool_last), .pool_blast(pool_blast),
        .pool_dst_addr(pool_dst_addr), .wr_last(wr_last), .dst_sel(dst_sel), .rmode(rmode), .zp_out(zp_out),
        .act_min(act_min), .n_classes(n_classes), .img_active(img_active), .img_h(img_h), .img_w(img_w),
        .img_packed(img_packed), .img_pad(img_pad), .img_started(img_started), .img_done(img_done),
        .res_start(res_start), .res_done(res_done), .perf_total(p0), .perf_mac(p1), .perf_wload(p2),
        .perf_ppu(p3), .perf_pool(p4), .img_count(ic), .perf_layer(pl), .dbg_layer(dbg_layer), .dbg_tile0(dbg_tile0));

    logic [15:0] src_size, dst_size;
    always_comb begin
        if (op == 4'd2)  src_size = {7'd0, CGi};
        else if (pk)     src_size = 16'(2 * Ho * Wo);
        else             src_size = 16'(H * W * CGi);
        dst_size = 16'(Ho * Wo * CGo);
    end

    always_comb begin
        if (!rst) begin
            if (src_re && !act_zero) assert ({5'd0, src_raddr} < src_size);                       // S1
            if (src_re) assert (src_bank == sb);
            if (act_issue && dst != 2'd2) assert ({5'd0, act_dst_addr} < dst_size);                // S2
            if (pool_issue) assert ({5'd0, pool_dst_addr} < dst_size);
            if (ws_re) assert (ws_raddr >= wb && {1'b0, ws_raddr} < {1'b0, wb} + 13'(NT * KT * 8)); // S3
            if (ps_re) assert (ps_raddr >= pb && {1'b0, ps_raddr} < {1'b0, pb} + 8'(NT * 8));     // S4
            if (act_issue) assert ({6'd0, act_acc_addr} < 16'(Ho * Wo));                           // S5
            if (desc_re) assert (desc_raddr == 4'd0);                                              // S6
        end
    end
endmodule
