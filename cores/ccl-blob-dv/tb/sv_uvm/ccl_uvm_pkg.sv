// =====================================================================================
//  NOT RUN — 尚未執行，需在 Vivado 主機 (Vivado 2024.1 xsim, UVM 1.2) 上跑。
//  Minimal SystemVerilog-UVM replay environment for ccl_top. It reads the SAME stimulus/expected files
//  produced in the cloud (tb/sv_uvm/export_stim.py): stim.txt (frames) and expect.txt (blob lists in
//  emission order + marker fields from golden/ccl_model.py), drives them with random TVALID gaps and
//  TREADY back-pressure, and compares exactly. Concurrent SVA (tb/sva/ccl_sva.sv) is bound as in Verilator.
// =====================================================================================
`include "uvm_macros.svh"
package ccl_uvm_pkg;
  import uvm_pkg::*;

  class frame_item extends uvm_sequence_item;
    int w, h, min_area;
    byte unsigned pix[];
    `uvm_object_utils(frame_item)
    function new(string name = "frame_item"); super.new(name); endfunction
  endclass

  class blob_rec extends uvm_object;
    int unsigned xmin, ymin, bw, bh, area, sx, sy;
    `uvm_object_utils(blob_rec)
    function new(string name = "blob_rec"); super.new(name); endfunction
    function string s(); return $sformatf("(%0d,%0d,%0d,%0d,%0d,%0d,%0d)", xmin, ymin, bw, bh, area, sx, sy); endfunction
  endclass

  class marker_item extends uvm_sequence_item;
    blob_rec blobs[$];
    int unsigned frame_id, blob_count, labels_used, framing, overflow;
    `uvm_object_utils(marker_item)
    function new(string name = "marker_item"); super.new(name); endfunction
  endclass

  // ---------------------------------------------------------------- sequence: replay stim.txt
  class replay_seq extends uvm_sequence #(frame_item);
    `uvm_object_utils(replay_seq)
    string path;
    function new(string name = "replay_seq"); super.new(name); endfunction
    task body();
      int fd, w, h, ma, v;
      fd = $fopen(path, "r");
      if (fd == 0) `uvm_fatal("SEQ", {"cannot open ", path})
      while ($fscanf(fd, "%d %d %d", w, h, ma) == 3) begin
        frame_item it = frame_item::type_id::create("it");
        it.w = w; it.h = h; it.min_area = ma; it.pix = new[w * h];
        foreach (it.pix[i]) begin void'($fscanf(fd, "%d", v)); it.pix[i] = v; end
        start_item(it); finish_item(it);
      end
      $fclose(fd);
    endtask
  endclass

  // ---------------------------------------------------------------- video driver (AXI4-Stream master)
  class video_driver extends uvm_driver #(frame_item);
    `uvm_component_utils(video_driver)
    virtual ccl_if vif;
    int gap_pct = 20;
    function new(string n, uvm_component p); super.new(n, p); endfunction
    function void build_phase(uvm_phase phase);
      if (!uvm_config_db#(virtual ccl_if)::get(this, "", "vif", vif)) `uvm_fatal("DRV", "no vif")
    endfunction
    task axil_write(bit [7:0] a, bit [31:0] d);
      @(posedge vif.clk);
      vif.awaddr <= a; vif.awvalid <= 1; vif.wdata <= d; vif.wstrb <= 4'hF; vif.wvalid <= 1; vif.bready <= 1;
      do @(posedge vif.clk); while (!(vif.awready && vif.wready));
      vif.awvalid <= 0; vif.wvalid <= 0;
      do @(posedge vif.clk); while (!vif.bvalid);
      vif.bready <= 0;
    endtask
    task run_phase(uvm_phase phase);
      vif.tvalid <= 0;
      forever begin
        seq_item_port.get_next_item(req);
        axil_write(8'h14, req.w); axil_write(8'h18, req.h); axil_write(8'h08, 1); axil_write(8'h0C, 0);
        axil_write(8'h10, req.min_area);
        foreach (req.pix[i]) begin
          while ($urandom_range(99) < gap_pct) begin vif.tvalid <= 0; @(posedge vif.clk); end
          vif.tdata <= req.pix[i]; vif.tuser <= (i == 0); vif.tlast <= ((i % req.w) == req.w - 1); vif.tvalid <= 1;
          do @(posedge vif.clk); while (!vif.tready);
        end
        vif.tvalid <= 0;
        seq_item_port.item_done();
      end
    endtask
  endclass

  // ---------------------------------------------------------------- blob monitor (+ TREADY back-pressure)
  class blob_monitor extends uvm_monitor;
    `uvm_component_utils(blob_monitor)
    virtual ccl_if vif;
    uvm_analysis_port #(marker_item) ap;
    int bp_pct = 30;
    function new(string n, uvm_component p); super.new(n, p); ap = new("ap", this); endfunction
    function void build_phase(uvm_phase phase);
      if (!uvm_config_db#(virtual ccl_if)::get(this, "", "vif", vif)) `uvm_fatal("MON", "no vif")
    endfunction
    task run_phase(uvm_phase phase);
      bit [31:0] beats[$];
      forever begin
        vif.m_tready <= ($urandom_range(99) >= bp_pct);
        @(posedge vif.clk);
        if (vif.m_tvalid && vif.m_tready) begin
          beats.push_back(vif.m_tdata);
          if (vif.m_tlast) begin
            marker_item m = marker_item::type_id::create("m");
            for (int b = 0; b + 2 < beats.size(); b += 5) begin
              blob_rec r = blob_rec::type_id::create("r");
              r.xmin = beats[b][15:0]; r.ymin = beats[b][31:16]; r.bw = beats[b+1][15:0]; r.bh = beats[b+1][31:16];
              r.area = beats[b+2]; r.sx = beats[b+3]; r.sy = beats[b+4];
              m.blobs.push_back(r);
            end
            m.frame_id = beats[beats.size()-2][23:16]; m.blob_count = beats[beats.size()-2][15:0];
            m.labels_used = beats[beats.size()-1][31:16]; m.framing = beats[beats.size()-1][1];
            m.overflow = beats[beats.size()-1][0];
            ap.write(m);
            beats.delete();
          end
        end
      end
    endtask
  endclass

  // ---------------------------------------------------------------- scoreboard vs expect.txt (golden model)
  class ccl_scoreboard extends uvm_subscriber #(marker_item);
    `uvm_component_utils(ccl_scoreboard)
    string path; int fd; int n_ok, n_bad;
    function new(string n, uvm_component p); super.new(n, p); endfunction
    function void start_of_simulation_phase(uvm_phase phase); fd = $fopen(path, "r"); endfunction
    function void write(marker_item t);
      int nb, lu, ov; blob_rec e;
      void'($fscanf(fd, "%d %d %d", nb, lu, ov));
      if (nb != t.blobs.size() || lu != t.labels_used || ov != t.overflow) begin
        n_bad++; `uvm_error("SB", $sformatf("frame %0d: exp nb=%0d lu=%0d ov=%0d got %0d %0d %0d", t.frame_id, nb, lu, ov,
                                           t.blobs.size(), t.labels_used, t.overflow))
      end
      for (int i = 0; i < nb; i++) begin
        int v[7];
        foreach (v[k]) void'($fscanf(fd, "%d", v[k]));
        if (i < t.blobs.size() && (t.blobs[i].xmin != v[0] || t.blobs[i].ymin != v[1] || t.blobs[i].bw != v[2] ||
            t.blobs[i].bh != v[3] || t.blobs[i].area != v[4] || t.blobs[i].sx != v[5] || t.blobs[i].sy != v[6])) begin
          n_bad++; `uvm_error("SB", $sformatf("frame %0d blob %0d: got %s", t.frame_id, i, t.blobs[i].s()))
        end
      end
      n_ok++;
    endfunction
    function void report_phase(uvm_phase phase);
      `uvm_info("SB", $sformatf("frames=%0d errors=%0d", n_ok, n_bad), UVM_NONE)
    endfunction
  endclass

  class ccl_env extends uvm_env;
    `uvm_component_utils(ccl_env)
    uvm_sequencer #(frame_item) sqr; video_driver drv; blob_monitor mon; ccl_scoreboard sb;
    function new(string n, uvm_component p); super.new(n, p); endfunction
    function void build_phase(uvm_phase phase);
      sqr = uvm_sequencer#(frame_item)::type_id::create("sqr", this);
      drv = video_driver::type_id::create("drv", this);
      mon = blob_monitor::type_id::create("mon", this);
      sb  = ccl_scoreboard::type_id::create("sb", this);
      if (!$value$plusargs("EXP=%s", sb.path)) sb.path = "expect.txt";
    endfunction
    function void connect_phase(uvm_phase phase);
      drv.seq_item_port.connect(sqr.seq_item_export);
      mon.ap.connect(sb.analysis_export);
    endfunction
  endclass

  class ccl_replay_test extends uvm_test;
    `uvm_component_utils(ccl_replay_test)
    ccl_env env;
    function new(string n, uvm_component p); super.new(n, p); endfunction
    function void build_phase(uvm_phase phase); env = ccl_env::type_id::create("env", this); endfunction
    task run_phase(uvm_phase phase);
      replay_seq s = replay_seq::type_id::create("s");
      phase.raise_objection(this);
      if (!$value$plusargs("STIM=%s", s.path)) s.path = "stim.txt";
      s.start(env.sqr);
      #2ms;   // drain: last marker
      phase.drop_objection(this);
    endtask
  endclass
endpackage
