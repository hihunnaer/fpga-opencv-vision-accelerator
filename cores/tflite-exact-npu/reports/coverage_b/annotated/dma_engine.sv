//      // verilator_coverage annotation
        // v2.1 DMA engine: in-order command queue (QDEPTH = 4 entries) + one command in flight, AXI4 master
        // (64-bit data, INCR bursts of <= 256 beats that never cross a 256-word / 2 KB DRAM boundary, one burst
        // outstanding). A command moves `len` 64-bit words between DRAM (word address `dram`) and an on-chip SRAM:
        //   dir 0: DRAM -> SRAM  mem 0 ASRAM A, 1 ASRAM B, 2 WSRAM, 3 PSRAM (2 beats per 68-bit entry: lo, hi[3:0])
        //   dir 1: SRAM -> DRAM  mem 0 ASRAM A, 1 ASRAM B
        // The compiler only writes A / WSRAM / PSRAM and reads B while the core computes from A into B, so the engine
        // never competes with the datapath for an SRAM port (docs/spec.md §3b); the SRAM write is registered (one
        // cycle after the R handshake).
        //
        // Timing contract (mirrored by compiler/mbv2_compile.py: dma_duration / _write_burst):
        //   pop in S_IDLE at cycle p (FIFO non-empty since a push at <= p-1), S_ADDR at p+1;
        //   read burst of n beats: AR handshake in S_ADDR at a, beats accepted as they arrive (RREADY = 1), the last at e,
        //     next S_ADDR (or S_FIN) at e+1;
        //   write burst: AW handshake at a, S_WR from a+1 with a 4-entry read-ahead queue (SRAM read issued while
        //     queue + in-flight < 3, data queued the cycle after), WVALID = queue non-empty, then S_B until BVALID, next
        //     S_ADDR / S_FIN at the B handshake + 1;
        //   S_FIN: `cnt` (outstanding commands, queued + in flight) decrements at the end of S_FIN, S_IDLE follows.
        // All state advances on ce only; the sequencer never ends an inference with commands outstanding, so ce = 0
        // (result back-pressure) never meets an active transfer.
        module dma_engine (
            input  logic         clk,
            input  logic         rst,
            input  logic         ce,
            // command push from the sequencer
            input  logic         cmd_push,
            input  logic [53:0]  cmd,          // {dir, mem[1:0], sram[12:0], dram[23:0], len[13:0]}
            output logic         full,
            output logic [2:0]   cnt,
            // AXI4 master (read)
            output logic [31:0]  m_araddr,
            output logic [7:0]   m_arlen,
            output logic         m_arvalid,
            input  logic         m_arready,
            input  logic [63:0]  m_rdata,
            input  logic         m_rvalid,
            output logic         m_rready,
            // AXI4 master (write)
            output logic [31:0]  m_awaddr,
            output logic [7:0]   m_awlen,
            output logic         m_awvalid,
            input  logic         m_awready,
            output logic [63:0]  m_wdata,
            output logic         m_wvalid,
            input  logic         m_wready,
            output logic         m_wlast,
            input  logic         m_bvalid,
            output logic         m_bready,
            // SRAM write (registered)
            output logic         sw_we,
            output logic [1:0]   sw_mem,
            output logic [12:0]  sw_addr,
            output logic [63:0]  sw_data,
            output logic [3:0]   sw_phi,       // PSRAM entry bits [67:64]
            // SRAM read (dir 1)
            output logic         sr_re,
            output logic         sr_bank,
            output logic [10:0]  sr_addr,
            input  logic [63:0]  sr_data
        );
            localparam logic [2:0] S_IDLE = 3'd0, S_ADDR = 3'd1, S_RD = 3'd2, S_WR = 3'd3, S_B = 3'd4, S_FIN = 3'd5;
            logic [2:0] state;
        
            // command FIFO
            logic [53:0] fifo [0:3];
            logic [1:0]  wp, rp;
            logic [2:0]  fcnt;
            assign full = (fcnt == 3'd4);
        
            // current command
            logic        dir;
            logic [1:0]  mem;
            logic [12:0] sptr;
            logic [23:0] dptr;
            logic [13:0] rem;
            logic [8:0]  bl, bcnt;        // burst length / beats done
            logic        phalf;           // PSRAM: low word of an entry received
            logic [63:0] plo;
            logic        busy;
        
            // burst length: min(rem, 256 - dptr[7:0])
            logic [8:0] room, blen;
 000003     always_comb begin
 000003         room = 9'd256 - {1'b0, dptr[7:0]};
 000003         blen = (rem < {5'd0, room}) ? rem[8:0] : room;
            end
        
            // write read-ahead queue (4 entries)
            logic [63:0] q [0:3];
            logic [1:0]  qh, qt;
            logic [2:0]  qn;
            logic        infl;
            logic [8:0]  rdn;             // SRAM reads issued in this burst
            logic        issue, fire;
 000003     always_comb begin
 000003         issue = (state == S_WR) && (rdn < bl) && ({1'b0, qn} + {3'd0, infl} < 4'd3);
 000003         fire  = (state == S_WR) && (qn != 3'd0) && m_wready;
            end
        
            assign m_araddr  = {5'd0, dptr, 3'b000};
            assign m_awaddr  = {5'd0, dptr, 3'b000};
            assign m_arlen   = blen[7:0] - 8'd1;
            assign m_awlen   = blen[7:0] - 8'd1;
            assign m_arvalid = ce && (state == S_ADDR) && !dir;
            assign m_awvalid = ce && (state == S_ADDR) && dir;
            assign m_rready  = ce && (state == S_RD);
            assign m_wvalid  = ce && (state == S_WR) && (qn != 3'd0);
            assign m_wdata   = q[qh];
            assign m_wlast   = (bcnt == bl - 9'd1);
            assign m_bready  = ce && (state == S_B);
            assign sr_re     = ce && issue;
            assign sr_bank   = mem[0];
            assign sr_addr   = sptr[10:0];
        
            logic done;
            assign done = (state == S_FIN);
        
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             state <= S_IDLE; wp <= 2'd0; rp <= 2'd0; fcnt <= 3'd0; cnt <= 3'd0; busy <= 1'b0;
 000066             sw_we <= 1'b0; qn <= 3'd0; qh <= 2'd0; qt <= 2'd0; infl <= 1'b0; phalf <= 1'b0;
 000528         end else if (ce) begin
 10627298             sw_we <= 1'b0;
                    // FIFO / outstanding count
 002343             if (cmd_push && !full) begin
 002343                 fifo[wp] <= cmd;
 002343                 wp <= wp + 2'd1;
                    end
 10627298             fcnt <= fcnt + {2'd0, cmd_push && !full} - {2'd0, (state == S_IDLE) && (fcnt != 3'd0)};
 10627298             cnt  <= cnt + {2'd0, cmd_push && !full} - {2'd0, done};
 10627298             case (state)
 002343                 S_IDLE: if (fcnt != 3'd0) begin
 002343                     {dir, mem, sptr, dptr, rem} <= fifo[rp];
 002343                     rp <= rp + 2'd1;
 002343                     busy <= 1'b1;
 002343                     phalf <= 1'b0;
 002343                     state <= S_ADDR;
                        end
 007372                 S_ADDR: begin
 007372                     bl <= blen; bcnt <= 9'd0; rdn <= 9'd0;
 007372                     qn <= 3'd0; qh <= 2'd0; qt <= 2'd0; infl <= 1'b0;
 001880                     if (!dir && m_arready) state <= S_RD;
 001880                     if (dir && m_awready) state <= S_WR;
                        end
 104348                 S_RD: if (m_rvalid) begin
                            // registered SRAM write; PSRAM: an entry per two beats
 076894                     if (mem == 2'd3) begin
 038447                         if (!phalf) plo <= m_rdata;
 038447                         else begin
 038447                             sw_we <= 1'b1; sw_mem <= mem; sw_addr <= sptr; sw_data <= plo; sw_phi <= m_rdata[3:0];
 038447                             sptr <= sptr + 13'd1;
                                end
 076894                         phalf <= !phalf;
 963911                     end else begin
 963911                         sw_we <= 1'b1; sw_mem <= mem; sw_addr <= sptr; sw_data <= m_rdata; sw_phi <= 4'd0;
 963911                         sptr <= sptr + 13'd1;
                            end
 1040805                     bcnt <= bcnt + 9'd1;
 005492                     if (bcnt == bl - 9'd1) begin
 005492                         dptr <= dptr + {15'd0, bl};
 005492                         rem <= rem - {5'd0, bl};
 005492                         state <= (rem == {5'd0, bl}) ? S_FIN : S_ADDR;
                            end
                        end
 313861                 S_WR: begin
 003760                     if (issue) begin
 310101                         sptr <= sptr + 13'd1;
 310101                         rdn <= rdn + 9'd1;
                            end
 313861                     infl <= issue;
 003760                     if (infl) begin
 310101                         q[qt] <= sr_data;
 310101                         qt <= qt + 2'd1;
                            end
 313861                     qn <= qn + {2'd0, infl} - {2'd0, fire};
 003760                     if (fire) begin
 310101                         qh <= qh + 2'd1;
 310101                         bcnt <= bcnt + 9'd1;
 001880                         if (bcnt == bl - 9'd1) state <= S_B;
                            end
                        end
 001880                 S_B: if (m_bvalid) begin
 001880                     dptr <= dptr + {15'd0, bl};
 001880                     rem <= rem - {5'd0, bl};
 001880                     state <= (rem == {5'd0, bl}) ? S_FIN : S_ADDR;
                        end
 002343                 S_FIN: begin
 002343                     busy <= 1'b0;
 002343                     state <= S_IDLE;
                        end
%000000                 default: state <= S_IDLE;
                    endcase
                end
            end
            /* verilator lint_off UNUSEDSIGNAL */
            logic unused_busy;
            assign unused_busy = busy;
            /* verilator lint_on UNUSEDSIGNAL */
        endmodule
        
