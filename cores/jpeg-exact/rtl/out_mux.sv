// out_mux: header ROM template (patched SOF0 height/width and DQT payloads),
// then the stuffed scan bytes from out_fifo, then EOI with TLAST.
// v4.0 optimize: the template's Annex K DHT range [DHT_IDX, SOS_IDX) is replaced by one DHT
// segment per table (DC0, AC0[, DC1, AC1]) read from huff_opt's byte RAM (2 clocks per byte).
// v4.1 progressive: template [0, DHT_IDX) with the SOF marker 0xC2, then per scan (requested by
// prog_engine with hdr_go): the scan's DHT segments, a generated SOS, hdr_done, the scan bytes
// from the FIFO up to their `last`; after the final scan EOI.
module out_mux (
  input  logic        clk,
  input  logic        rst,
  input  logic        frame_start,
  input  logic [1:0]  mode,         // 0 gray, 1 4:4:4, 2 4:2:0
  input  logic        opt,          // optimized tables: DHT from huff_opt
  input  logic        prog,         // v4.1 progressive (sampled at frame_start)
  input  logic        hdr_go,       // scan header request + descriptor
  input  logic [3:0]  sd_mask,
  input  logic [1:0]  sd_ns,
  input  logic [1:0]  sd_c0,
  input  logic [5:0]  sd_ss,
  input  logic [5:0]  sd_se,
  input  logic [3:0]  sd_ah,
  input  logic [3:0]  sd_al,
  input  logic        sd_final,
  input  logic [15:0] ri,           // v4.2 restart interval (sampled at frame_start): DRI before SOS
  output logic        hdr_done,
  input  logic [35:0] nvals,        // HUFFVAL count per table (9 bits each)
  output logic [10:0] hv_raddr,     // huff_opt DHT byte RAM {t, idx}
  input  logic [7:0]  hv_rdata,
  input  logic [11:0] width,
  input  logic [15:0] height,
  // quant table read port (async) {table, nat}
  output logic [6:0]  qt_addr,
  input  logic [7:0]  qt_data,
  // scan bytes {last, byte}
  input  logic [8:0]  fifo_data,
  input  logic        fifo_valid,
  output logic        fifo_ready,
  // m_axis
  output logic [7:0]  m_tdata,
  output logic        m_tlast,
  output logic        m_tvalid,
  input  logic        m_tready,
  output logic        busy,
  output logic        file_done
);
  `include "gen/hdr_rom.svh"
  `include "gen/zigzag.svh"

  localparam logic [3:0] S_IDLE = 4'd0, S_HDR = 4'd1, S_SCAN = 4'd2, S_EOI0 = 4'd3, S_EOI1 = 4'd4,
                         S_DHT = 4'd5, S_PWAIT = 4'd6, S_SOS = 4'd7, S_DRI = 4'd8;
  logic [3:0] state;
  logic [15:0] rq;               // restart interval of this file
  logic [7:0]  rbyte;
  always_comb begin
    case (spos[2:0])
      3'd0: rbyte = 8'hFF;
      3'd1: rbyte = 8'hDD;
      3'd2: rbyte = 8'h00;
      3'd3: rbyte = 8'h04;
      3'd4: rbyte = rq[15:8];
      default: rbyte = rq[7:0];
    endcase
  end
  logic       pq;                // this file is progressive
  // progressive scan descriptor: pending (from hdr_go) and current
  logic       p_pend;
  logic [3:0] p_mask;
  logic [1:0] p_ns, c_ns, p_c0, c_c0;
  logic [5:0] p_ss, c_ss, p_se, c_se;
  logic [3:0] p_ah, c_ah, p_al, c_al;
  logic       p_final, c_final;
  logic [3:0] dmask;
  logic [4:0] spos;
  // first table in a mask, next table after dt
  function automatic [2:0] first_t(input logic [3:0] m);   // {found, t}
    if (m[0]) first_t = 3'b100; else if (m[1]) first_t = 3'b101;
    else if (m[2]) first_t = 3'b110; else if (m[3]) first_t = 3'b111; else first_t = 3'b000;
  endfunction
  logic [2:0] nxt, pfirst;
  assign pfirst = first_t(p_mask);
  always_comb begin
    case (dt)
      2'd0: nxt = first_t({dmask[3:1], 1'b0});
      2'd1: nxt = first_t({dmask[3:2], 2'b0});
      2'd2: nxt = first_t({dmask[3], 3'b0});
      default: nxt = 3'b000;
    endcase
  end
  // SOS: FF DA 00 Ls Ns {Cid, Td|Ta} x Ns Ss Se AhAl
  logic       dcfirst;
  assign dcfirst = (c_ss == 6'd0) && (c_ah == 4'd0);
  function automatic [7:0] tsel(input logic dcf, input logic acs, input logic [1:0] c);
    tsel = dcf ? {3'd0, c != 2'd0, 4'd0} : (acs ? {7'd0, c != 2'd0} : 8'd0);
  endfunction
  logic [7:0] sbyte;
  logic [4:0] slast;
  assign slast = (c_ns == 2'd3) ? 5'd13 : 5'd9;
  always_comb begin
    case (spos)
      5'd0: sbyte = 8'hFF;
      5'd1: sbyte = 8'hDA;
      5'd2: sbyte = 8'h00;
      5'd3: sbyte = (c_ns == 2'd3) ? 8'd12 : 8'd8;
      5'd4: sbyte = {6'd0, c_ns};
      5'd5: sbyte = (c_ns == 2'd3) ? 8'd1 : {6'd0, c_c0} + 8'd1;
      5'd6: sbyte = tsel(dcfirst, c_se != 6'd0, (c_ns == 2'd3) ? 2'd0 : c_c0);
      default: begin
        if (c_ns == 2'd3) begin
          case (spos)
            5'd7: sbyte = 8'd2;
            5'd8: sbyte = tsel(dcfirst, c_se != 6'd0, 2'd1);
            5'd9: sbyte = 8'd3;
            5'd10: sbyte = tsel(dcfirst, c_se != 6'd0, 2'd2);
            5'd11: sbyte = {2'd0, c_ss};
            5'd12: sbyte = {2'd0, c_se};
            default: sbyte = {c_ah, c_al};
          endcase
        end else begin
          case (spos)
            5'd7: sbyte = {2'd0, c_ss};
            5'd8: sbyte = {2'd0, c_se};
            default: sbyte = {c_ah, c_al};
          endcase
        end
      end
    endcase
  end
  logic [9:0] hidx;
  logic [9:0] hlast, hend, dht_idx, sos_idx, sof_idx;
  assign hlast   = (mode != 2'd0) ? 10'(HDR_444_LEN - 1) : 10'(HDR_GRAY_LEN - 1);
  assign dht_idx = (mode != 2'd0) ? 10'(HDR_444_DHT_IDX) : 10'(HDR_GRAY_DHT_IDX);
  assign sos_idx = (mode != 2'd0) ? 10'(HDR_444_SOS_IDX) : 10'(HDR_GRAY_SOS_IDX);
  assign sof_idx = (mode != 2'd0) ? 10'(HDR_444_SOF_IDX) : 10'(HDR_GRAY_SOF_IDX);

  // DHT generator: per table FF C4 Lh Ll {Tc,Th} BITS[16] HUFFVAL[n]
  logic [1:0] dt;               // table {th, tc}
  logic [8:0] dpos;             // byte within the segment
  logic       dph;              // 0: address cycle, 1: byte cycle
  logic [8:0] dnv;
  logic [9:0] dlen;
  always_comb begin              // not nvals[9*dt +: 9]: Yosys builds a multiplier for 9*dt
    case (dt)
      2'd0: dnv = nvals[8:0];
      2'd1: dnv = nvals[17:9];
      2'd2: dnv = nvals[26:18];
      default: dnv = nvals[35:27];
    endcase
  end
  // registered: dt changes only at a segment start (dpos = 0, a literal byte), and every byte
  // takes 2 clocks, so dlen / dend are valid wherever they are used
  logic [9:0] dend;
  always_ff @(posedge clk) begin
    dlen <= 10'd19 + {1'b0, dnv};
    dend <= 10'd20 + {1'b0, dnv};
  end
  assign hv_raddr = {dt, dpos - 9'd5};
  logic [7:0] dbyte;
  always_comb begin
    case (dpos)
      9'd0: dbyte = 8'hFF;
      9'd1: dbyte = 8'hC4;
      9'd2: dbyte = {6'd0, dlen[9:8]};
      9'd3: dbyte = dlen[7:0];
      9'd4: dbyte = {3'd0, dt[0], 3'd0, dt[1]};
      default: dbyte = hv_rdata;
    endcase
  end

  // header byte generator: 3-stage prefetch pipeline
  //   ROM -> ent_q (EBR output) -> {ent2_q, qa_q} (zig-zag map) -> qtab mux/decode -> hq
  // so the ROM read, the zig-zag map and the 128:1 qtab mux are in separate cycles
  logic [9:0] ent_q, ent2_q;
  logic [6:0] qa_q;
  logic       ent_v, ent2_v, hq_v, issue, take, gce;
  logic [7:0] hq;
  logic [9:0] sent;
  assign issue = (state == S_HDR) && (hidx <= hend);
  assign qt_addr = qa_q;
  logic [7:0] hbyte;
  always_comb begin
    case (ent2_q[9:8])
      2'd1: hbyte = qt_data;
      2'd2: case (ent2_q[1:0])
              2'd0: hbyte = height[15:8];
              2'd1: hbyte = height[7:0];
              2'd2: hbyte = {4'd0, width[11:8]};
              default: hbyte = width[7:0];
            endcase
      default: hbyte = ent2_q[7:0];
    endcase
  end

  logic ce;
  assign ce         = !m_tvalid || m_tready;
  assign fifo_ready = ce && (state == S_SCAN);
  assign busy       = (state != S_IDLE);
  assign take       = ce && (state == S_HDR) && hq_v;
  assign gce        = !hq_v || take;

  always_ff @(posedge clk) begin
    if (rst || state != S_HDR) begin
      ent_v  <= 1'b0;
      ent2_v <= 1'b0;
      hq_v   <= 1'b0;
    end else if (gce) begin
      ent_v  <= issue;
      ent2_v <= ent_v;
      hq_v   <= ent2_v;
    end
    if (gce) begin
      if (mode == 2'd2 && hidx == 10'(HDR_444_YSAMP_IDX)) ent_q <= {2'd0, 8'h22};   // 4:2:0 Y 2x2
      else if (pq && hidx == sof_idx) ent_q <= {2'd0, 8'hC2};                       // SOF2
      else ent_q <= (mode != 2'd0) ? hdr_444(hidx) : hdr_gray(hidx);
      ent2_q <= ent_q;
      qa_q   <= {ent_q[6], nat_of_zz(ent_q[5:0])};
      hq     <= hbyte;
    end
  end

  always_ff @(posedge clk) begin
    file_done <= 1'b0;
    hdr_done  <= 1'b0;
    if (hdr_go) begin
      p_pend <= 1'b1;
      p_mask <= sd_mask; p_ns <= sd_ns; p_c0 <= sd_c0; p_ss <= sd_ss; p_se <= sd_se;
      p_ah <= sd_ah; p_al <= sd_al; p_final <= sd_final;
    end
    if (rst) begin
      p_pend   <= 1'b0;
      state    <= S_IDLE;
      hidx     <= 10'd0;
      m_tvalid <= 1'b0;
      m_tlast  <= 1'b0;
    end else begin
      if (ce) m_tvalid <= 1'b0;
      case (state)
        S_IDLE: if (frame_start) begin
          state <= S_HDR;
          hidx  <= 10'd0;
          sent  <= 10'd0;
          pq    <= prog;
          rq    <= prog ? 16'd0 : ri;
          hend  <= (opt || prog) ? dht_idx - 10'd1 : (ri != 16'd0) ? sos_idx - 10'd1 : hlast;
        end
        S_HDR: begin
          if (gce && issue) hidx <= hidx + 10'd1;
          if (take) begin
            m_tvalid <= 1'b1;
            m_tdata  <= hq;
            m_tlast  <= 1'b0;
            sent     <= sent + 10'd1;
            if (sent == hend) begin
              if (pq) state <= S_PWAIT;
              else if (hend == sos_idx - 10'd1) begin state <= S_DRI; spos <= 5'd0; end
              else if (hend != hlast) begin
                state <= S_DHT;
                dmask <= (mode == 2'd0) ? 4'b0011 : 4'b1111;
                dt    <= 2'd0;
                dpos  <= 9'd0;
                dph   <= 1'b0;
              end else state <= S_SCAN;
            end
          end
        end
        S_DHT: begin
          if (!dph) dph <= 1'b1;            // hv_raddr settles, the RAM byte arrives next clock
          else if (ce) begin
            m_tvalid <= 1'b1;
            m_tdata  <= dbyte;
            m_tlast  <= 1'b0;
            dph      <= 1'b0;
            if ({1'b0, dpos} == dend) begin     // last byte of this segment
              dpos <= 9'd0;
              if (nxt[2]) dt <= nxt[1:0];
              else if (pq) begin state <= S_SOS; spos <= 5'd0; end
              else if (rq != 16'd0) begin state <= S_DRI; spos <= 5'd0; end
              else begin
                state <= S_HDR;
                hidx  <= sos_idx;
                sent  <= sos_idx;
                hend  <= hlast;
              end
            end else dpos <= dpos + 9'd1;
          end
        end
        S_DRI: if (ce) begin                      // FF DD 00 04 Rh Rl, then the template's SOS
          m_tvalid <= 1'b1;
          m_tdata  <= rbyte;
          m_tlast  <= 1'b0;
          if (spos == 5'd5) begin
            state <= S_HDR;
            hidx  <= sos_idx;
            sent  <= sos_idx;
            hend  <= hlast;
          end else spos <= spos + 5'd1;
        end
        S_SCAN: if (ce && fifo_valid) begin
          m_tvalid <= 1'b1;
          m_tdata  <= fifo_data[7:0];
          m_tlast  <= 1'b0;
          if (fifo_data[8]) state <= (pq && !c_final) ? S_PWAIT : S_EOI0;
        end
        S_PWAIT: if (p_pend && !hdr_go) begin       // next scan: its tables, then SOS
          p_pend <= 1'b0;
          c_ns <= p_ns; c_c0 <= p_c0; c_ss <= p_ss; c_se <= p_se;
          c_ah <= p_ah; c_al <= p_al; c_final <= p_final;
          dmask <= p_mask;
          dpos  <= 9'd0;
          dph   <= 1'b0;
          spos  <= 5'd0;
          if (pfirst[2]) begin dt <= pfirst[1:0]; state <= S_DHT; end
          else state <= S_SOS;
        end
        S_SOS: if (ce) begin
          m_tvalid <= 1'b1;
          m_tdata  <= sbyte;
          m_tlast  <= 1'b0;
          if (spos == slast) begin hdr_done <= 1'b1; state <= S_SCAN; end
          else spos <= spos + 5'd1;
        end
        S_EOI0: if (ce) begin
          m_tvalid <= 1'b1;
          m_tdata  <= 8'hFF;
          m_tlast  <= 1'b0;
          state    <= S_EOI1;
        end
        S_EOI1: if (ce) begin
          m_tvalid <= 1'b1;
          m_tdata  <= 8'hD9;
          m_tlast  <= 1'b1;
          state    <= S_IDLE;
          file_done <= 1'b1;
        end
        default: state <= S_IDLE;
      endcase
    end
  end
  wire unused = &{1'b0, dmask[0]};
endmodule
