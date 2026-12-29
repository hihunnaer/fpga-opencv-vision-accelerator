// h264_refstore.sv -- reference picture store for P pictures (Stretch 6).
// Two banks (ping-pong) of one decoded picture each (luma + Cb + Cr, 32-bit words), written from
// the decoder-output stream of h264_deblock (every word that leaves it, MB raster order,
// 64 Y + 16 Cb + 16 Cr words per MB), read by h264_me.
//   bank layout: Y at y*RSTR_Y + xw, Cb at RBASE_CB + y*RSTR_C + xw, Cr at RBASE_CR + ...
//   picture k is written to bank k & 1; pictures larger than P_MAX_W x P_MAX_H are counted
//   but not stored (they can never be referenced: h264_mb_core codes the next picture as IDR).
// The picture size travels through a 4-entry FIFO filled when the first word of a picture enters
// the deblocking engine (pic_in) and popped at the first output word of that picture.
// dpc counts pictures whose last word has been written (stage-A interlock: P picture n waits
// until dpc == n).
module h264_refstore #(
    parameter int P_MAX_W = 176,
    parameter int P_MAX_H = 144,
    parameter int RAW = $clog2(P_MAX_W * P_MAX_H * 3 / 8)    // one bank's word address width
) (
    input  logic        clk,
    input  logic        rst_n,
    // picture size at the deblocking input
    input  logic        pic_in,
    input  logic [7:0]  pic_w_mbs,
    input  logic [7:0]  pic_h_mbs,
    // decoder-output words
    input  logic        o_pop,
    input  logic [31:0] o_data,
    input  logic        o_first,          // first word of a picture
    input  logic        o_last_mb,        // last word of an MB
    // read port (h264_me), 2-cycle latency (EBR read + output register after the bank/cascade mux)
    input  logic        rd_bank,
    input  logic [RAW-1:0] rd_addr,
    output logic [31:0] rd_data,
    output logic [15:0] dpc
);
    localparam int RSTR_Y = P_MAX_W / 4;
    localparam int RSTR_C = P_MAX_W / 8;
    localparam int RBASE_CB = P_MAX_W * P_MAX_H / 4;
    localparam int RBASE_CR = RBASE_CB + P_MAX_W * P_MAX_H / 16;
    localparam int BW = RBASE_CR + P_MAX_W * P_MAX_H / 16;     // words per bank
    localparam logic [7:0] MAXWM = 8'(P_MAX_W / 16);
    localparam logic [7:0] MAXHM = 8'(P_MAX_H / 16);

    // one memory per bank (no bank-offset adder on the address paths); writes are registered once
    // (address computed from the decoder-output word, written one cycle later), dpc follows the write
    logic [31:0] mem0 [0:BW-1];
    logic [31:0] mem1 [0:BW-1];
    logic        we, we_r, wb_r, we_2, wb_2;
    logic [RAW-1:0] wa_r;
    logic [31:0] wd_r, wd_2, q0, q1;
    logic [1:0]  wpl, wpl_r;            // plane of the word: 0 Y, 1 Cb, 2 Cr
    logic [11:0] wrow, wcol, wrow_r, wcol_r;
    logic [15:0] dpc_d;
    logic        rb_r;
    logic [15:0] dpc_i;
    always_ff @(posedge clk) begin
        // stage 1: plane / row / column (no arithmetic); stage 2: address; stage 3: write
        we_r <= rst_n && we; wd_r <= o_data; wpl_r <= wpl; wrow_r <= wrow; wcol_r <= wcol;
        we_2 <= rst_n && we_r; wd_2 <= wd_r; wb_2 <= wb_r;
        case (wpl_r)
            2'd0:    wa_r <= RAW'(32'(wrow_r) * RSTR_Y + 32'(wcol_r));
            2'd1:    wa_r <= RAW'(RBASE_CB + 32'(wrow_r) * RSTR_C + 32'(wcol_r));
            default: wa_r <= RAW'(RBASE_CR + 32'(wrow_r) * RSTR_C + 32'(wcol_r));
        endcase
        dpc_d <= rst_n ? dpc_i : 16'd0;
        dpc   <= rst_n ? dpc_d : 16'd0;
        if (we_2 && !wb_2) mem0[wa_r] <= wd_2;
        if (we_2 &&  wb_2) mem1[wa_r] <= wd_2;
        q0 <= mem0[rd_addr];
        q1 <= mem1[rd_addr];
        rb_r <= rd_bank;
        rd_data <= rb_r ? q1 : q0;
    end

    // size FIFO
    logic [15:0] sf [0:3];
    logic [1:0]  sf_w, sf_r;
    logic [7:0]  cw, ch;               // size of the picture being written
    logic        cok;                  // fits the store
    logic        wbank;
    logic [7:0]  mbx, mby;
    logic [6:0]  wi;                   // word in MB
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            sf_w <= '0; sf_r <= '0; wbank <= 1'b1; mbx <= '0; mby <= '0; wi <= '0; dpc_i <= '0;
            cw <= '0; ch <= '0; cok <= 1'b0;
        end else begin
            if (pic_in) begin sf[sf_w] <= {pic_w_mbs, pic_h_mbs}; sf_w <= sf_w + 2'd1; end
            if (o_pop) begin
                if (o_first) begin
                    {cw, ch} <= sf[sf_r];
                    cok <= (sf[sf_r][15:8] <= MAXWM) && (sf[sf_r][7:0] <= MAXHM);
                    sf_r <= sf_r + 2'd1;
                    wbank <= ~wbank;
                    mbx <= '0; mby <= '0;
                    wi <= 7'd1;
                end else if (o_last_mb) begin
                    wi <= '0;
                    if (mbx == cw - 8'd1) begin
                        mbx <= '0;
                        if (mby == ch - 8'd1) begin mby <= '0; dpc_i <= dpc_i + 16'd1; end
                        else mby <= mby + 8'd1;
                    end else mbx <= mbx + 8'd1;
                end else wi <= wi + 7'd1;
            end
        end
    end
    // write address of the current word (the first word of a picture uses the new size / bank)
    logic wb_c;
    always_ff @(posedge clk) wb_r <= wb_c;
    always_comb begin
        logic [7:0]  x, y, w, h;
        logic        b, ok;
        logic [6:0]  i;
        if (o_first) begin
            {w, h} = sf[sf_r]; b = ~wbank; x = '0; y = '0; i = '0;
            ok = (w <= MAXWM) && (h <= MAXHM);
        end else begin
            w = cw; h = ch; b = wbank; x = mbx; y = mby; i = wi; ok = cok;
        end
        if (i < 7'd64) begin
            wpl = 2'd0; wrow = {y, i[5:2]}; wcol = {2'b00, x, i[1:0]};
        end else begin
            wpl = (i < 7'd80) ? 2'd1 : 2'd2; wrow = {1'b0, y, i[3:1]}; wcol = {3'b000, x, i[0]};
        end
        we = o_pop && ok;
        wb_c = b;
    end
endmodule
