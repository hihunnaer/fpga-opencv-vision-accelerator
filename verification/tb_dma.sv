module tb_dma;
    reg clk = 0, rst = 1;
    always #5 clk = ~clk;
    reg [10:0] width, height;
    reg [7:0] s_axis_tdata;
    reg s_axis_tvalid = 0, s_axis_tlast, m_axis_tready = 0;
    wire [7:0] m_axis_tdata;
    wire m_axis_tvalid, m_axis_tlast, m_axis_tuser, s_axis_tready, packet_error;
    dma_to_video dut (.*);

    integer seed = 814, gaps = 0, stalls = 0, checked = 0;
    // fault 1 means early TLAST, 2 means missing TLAST, 3 means bad geometry.
    task automatic stream(input integer w, h, frames, fault);
        integer n, sent, seen, limit;
        reg held, took;
        reg [9:0] payload;
        begin
            width = w; height = h; n = w*h; sent = 0; seen = 0; held = 0;
            limit = fault == 1 ? 2 : fault == 2 ? n-1 : fault == 3 ? 0 : frames*n;
            while (seen < limit || (fault && !packet_error)) begin
                if (!s_axis_tvalid && sent < n*frames) begin
                    s_axis_tvalid = ($urandom % 4) != 0;
                    s_axis_tdata = sent[7:0];
                    s_axis_tlast = fault == 1 ? sent == 2 : fault != 2 && sent % n == n-1;
                    if (!s_axis_tvalid) gaps = gaps + 1;
                end
                m_axis_tready = ($urandom % 3) != 0;
                @(posedge clk);
                took = s_axis_tvalid && s_axis_tready;
                if (held && {m_axis_tvalid, m_axis_tuser, m_axis_tlast, m_axis_tdata} !== {1'b1, payload})
                    $fatal(1, "stalled beat changed");
                payload = {m_axis_tuser, m_axis_tlast, m_axis_tdata};
                held = m_axis_tvalid && !m_axis_tready;
                if (held) stalls = stalls + 1;
                if (m_axis_tvalid && m_axis_tready) begin
                    if (seen >= limit || payload !== {seen % n == 0, seen % w == w-1, seen[7:0]})
                        $fatal(1, "bad pixel or sideband at %0d", seen);
                    seen = seen + 1;
                end
                @(negedge clk);
                if (took) begin sent = sent + 1; s_axis_tvalid = 0; end
            end
            if (sent != limit + (fault != 0) || m_axis_tvalid || packet_error !== (fault != 0))
                $fatal(1, "incorrect length or error flag");
            if (fault) begin
                repeat (4) begin
                    @(negedge clk);
                    if (s_axis_tready || !packet_error) $fatal(1, "error did not latch");
                end
                rst = 1; @(negedge clk); rst = 0;
            end else checked = checked + seen;
        end
    endtask

    initial begin
        seed = $urandom(seed);
        repeat (3) @(negedge clk);
        rst = 0;
        stream(3, 3, 2, 0);
        stream(17, 31, 4, 0);
        stream(17, 31, 1, 1);
        stream(17, 31, 1, 2);
        stream(1025, 3, 1, 3);
        stream(1024, 3, 1, 0);
        stream(3, 1024, 1, 0);
        if (!stalls || !gaps) $fatal(1, "missing stall coverage");
        $display("PASS 8 frames, %0d pixels, %0d gaps, %0d stalls, 3 rejected packets", checked, gaps, stalls);
        $finish;
    end
    initial #1000000 $fatal(1, "timeout");
endmodule
