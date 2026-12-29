//      // verilator_coverage annotation
        // frame_guard: x/y counters against the shadowed WIDTH/HEIGHT, sticky framing
        // errors, and synthetic fill of an aborted frame so the pipeline drains.
        // See docs/spec.md section 3.
        module frame_guard (
          input  logic        clk,
          input  logic        rst,
          // configuration (live registers, shadowed at SOF)
          input  logic        cfg_enable,
          input  logic [1:0]  cfg_mode,
          input  logic [15:0] cfg_width,
          input  logic [15:0] cfg_height,
          input  logic        enc_idle,     // previous file fully sent
          input  logic        cfg_extra_bad, // v4.1: PROGRESSIVE frame larger than the coefficient buffer
          // AXI4-Stream video in
          input  logic [23:0] s_tdata,
          input  logic        s_tuser,
          input  logic        s_tlast,
          input  logic        s_tvalid,
          output logic        s_tready,
          // pixel stream out: {eof, eol, data}
          output logic [25:0] px_data,
          output logic        px_valid,
          input  logic        px_ready,
          // frame control
          output logic        frame_start,  // 1-cycle pulse
          output logic [1:0]  sh_mode,
          output logic [11:0] sh_width,
          output logic [15:0] sh_height,
          output logic [4:0]  err_pulse,    // {badcfg, midsof, nosof, late, early}
          output logic        active        // a frame is being accepted or filled
        );
          localparam logic [1:0] S_IDLE = 2'd0, S_ACTIVE = 2'd1, S_FILL = 2'd2;
          logic [1:0]  state;
          logic [11:0] x;
          logic [15:0] y;
          logic        drop_mode;
          logic [11:0] w_m1;              // WIDTH-1 and HEIGHT-1, registered at SOF (timing)
          logic [15:0] h_m1;
        
          logic last_x, last_y, at_origin;
          assign last_x    = (x == w_m1);
          assign last_y    = (y == h_m1);
          assign at_origin = (x == 12'd0) && (y == 16'd0);
        
          logic start_ok, cfg_ok;
          logic e_mid, e_early, e_late, any_err;
          assign e_mid   = s_tuser && !at_origin;
          assign e_early = !e_mid && s_tlast && !last_x;
          assign e_late  = !e_mid && !s_tlast && last_x;
          assign any_err = e_mid || e_early || e_late;
        
 000519   always_comb begin
 000519     s_tready = 1'b0;
 000519     px_valid = 1'b0;
 000519     px_data  = {last_x && last_y, last_x, s_tdata};
 000519     case (state)
 8142034       S_IDLE:   s_tready = !s_tuser || (start_ok && !cfg_ok);  // drop stray pixels; SOF waits
 10004552       S_ACTIVE: begin
                // a mid-frame SOF is held (not consumed): it starts the next frame after the fill
 10004552         s_tready = any_err ? !e_mid : px_ready;
 10004552         px_valid = s_tvalid && !any_err;
              end
 008821       S_FILL: begin
 008821         s_tready = !s_tuser;                         // discard until the next SOF
 008821         px_valid = 1'b1;
 008821         px_data  = {last_x && last_y, last_x, 24'd0};
              end
%000000       default: ;
            endcase
          end
        
          assign cfg_ok   = (cfg_width != 16'd0) && (cfg_width <= 16'd2048) &&
                            (cfg_height != 16'd0) && (cfg_height <= 16'd65500) &&
                            (cfg_mode != 2'd3) && !cfg_extra_bad;   // libjpeg JPEG_MAX_DIMENSION
          assign start_ok = (state == S_IDLE) && s_tvalid && s_tuser && cfg_enable && enc_idle;
          assign active   = (state != S_IDLE);
        
 18154888   always_ff @(posedge clk) begin
 18154888     frame_start <= 1'b0;
 18154888     err_pulse   <= 5'd0;
 008826     if (rst) begin
 008826       state     <= S_IDLE;
 008826       x         <= 12'd0;
 008826       y         <= 16'd0;
 008826       drop_mode <= 1'b0;
 008826       sh_mode   <= 2'd0;
 008826       sh_width  <= 12'd1;
 008826       sh_height <= 16'd1;
 008826       w_m1      <= 12'd0;
 008826       h_m1      <= 16'd0;
 18146062     end else begin
 18146062       case (state)
 8132689         S_IDLE: begin
 000002           if (start_ok && !cfg_ok) begin
                    // WIDTH/HEIGHT out of range: refuse the frame, drop its pixels
 000002             err_pulse[4] <= 1'b1;
 000002             drop_mode    <= 1'b1;
 000570           end else if (start_ok) begin
 000570             sh_mode     <= cfg_mode;
 000570             sh_width    <= cfg_width[11:0];
 000570             sh_height   <= cfg_height;
 000570             w_m1        <= 12'(cfg_width - 16'd1);
 000570             h_m1        <= cfg_height - 16'd1;
 000570             x           <= 12'd0;
 000570             y           <= 16'd0;
 000570             drop_mode   <= 1'b0;
 000570             frame_start <= 1'b1;
 000570             state       <= S_ACTIVE;
 082758           end else if (s_tvalid && !s_tuser) begin
 000002             if (!drop_mode) err_pulse[2] <= 1'b1;    // missing SOF
 082758             drop_mode <= 1'b1;
                  end
                end
 10004552         S_ACTIVE: begin
 000013           if (s_tvalid && any_err) begin
 000013             err_pulse <= {1'b0, e_mid, 1'b0, e_late, e_early};
 000013             drop_mode <= 1'b1;
 000013             state     <= S_FILL;
 4233167           end else if (s_tvalid && px_ready) begin
 026650             if (last_x) begin
 026650               x <= 12'd0;
 026650               y <= y + 16'd1;
 000557               if (last_y) state <= S_IDLE;
 5744722             end else begin
 5744722               x <= x + 12'd1;
                    end
                  end
                end
 008821         S_FILL: begin
 000635           if (px_ready) begin
 000180             if (last_x) begin
 000180               x <= 12'd0;
 000180               y <= y + 16'd1;
 000013               if (last_y) state <= S_IDLE;
 008006             end else begin
 008006               x <= x + 12'd1;
                    end
                  end
                end
%000000         default: state <= S_IDLE;
              endcase
            end
          end
        endmodule
        
