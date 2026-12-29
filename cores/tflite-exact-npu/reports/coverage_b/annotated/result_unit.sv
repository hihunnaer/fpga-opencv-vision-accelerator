//      // verilator_coverage annotation
        // Result path: logit buffer (16 x s8), argmax (lowest index on ties), m_axis_res stream.
        // Beat 0 = class index, beats 1..n = sign-extended logits, TLAST on the last beat.
        module result_unit #(
            parameter int COLS = 8     // lanes of one PPU vector (4 / 8 / 16)
        ) (
            input  logic        clk,
            input  logic        rst,
            input  logic        ce,
            // logit writes from the PPU (one vector = COLS logits)
            input  logic        lw_en,
            input  logic [1:0]  lw_pos,        // vector position: logits lw_pos*COLS .. +COLS-1 (COLS 8: 0/1)
            input  logic [COLS*8-1:0] lw_data,
            input  logic        start,
            input  logic [4:0]  n_classes,
            output logic        done,
            output logic [31:0] m_tdata,
            output logic        m_tvalid,
            output logic        m_tlast,
            input  logic        m_tready
        );
            logic [127:0] lg;
            logic [1:0]   st;          // 0 idle, 1 argmax scan, 2 stream
            logic [4:0]   n, i, beat;
            logic [3:0]   best_i;
            logic [7:0]   best_v;
        
            logic [7:0] cur;
 000003     always_comb begin
 000003         cur      = lg[i[3:0]*8 +: 8];
 000003         m_tvalid = (st == 2'd2);
 000003         m_tlast  = (st == 2'd2) && (beat == n);
 3080092         if (beat == 5'd0) m_tdata = {28'd0, best_i};
 7547803         else              m_tdata = {{24{lg[(beat[3:0]-4'd1)*8 + 7]}}, lg[(beat[3:0]-4'd1)*8 +: 8]};
 000003         done     = (st == 2'd2) && m_tready && (beat == n);
            end
        
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             st <= 2'd0; n <= 5'd1; i <= 5'd0; beat <= 5'd0; best_i <= 4'd0; best_v <= 8'd0;
 000528         end else if (ce) begin
 10627298             for (int p = 0; p < 16 / COLS; p++)
 000293                 if (lw_en && lw_pos == p[1:0]) lg[p*COLS*8 +: COLS*8] <= lw_data;
 10627298             case (st)
 000149                 2'd0: if (start) begin
 000149                     n <= (n_classes == 5'd0) ? 5'd1 : ((n_classes > 5'd16) ? 5'd16 : n_classes);
 000149                     i <= 5'd1; best_i <= 4'd0; best_v <= lg[7:0];
 000149                     st <= 2'd1;
                        end
 001430                 2'd1: begin
 000149                     if (i >= n) begin
 000149                         st <= 2'd2; beat <= 5'd0;
 001281                     end else begin
 000365                         if ($signed(cur) > $signed(best_v)) begin best_v <= cur; best_i <= i[3:0]; end
 001281                         i <= i + 5'd1;
                            end
                        end
%000000                 2'd2: if (m_tready) begin
 000143                     if (beat == n) st <= 2'd0;
 001415                     else beat <= beat + 5'd1;
                        end
%000000                 default: st <= 2'd0;
                    endcase
                end
            end
        endmodule
        
