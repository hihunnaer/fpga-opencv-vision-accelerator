// Score four consecutive rasters without a reset between frames. The reference
// reads a complete frame by coordinate, independent of the DUT line buffers.
module tb_video;
    localparam integer W = 53, H = 37, PIXELS = W*H, N = 4*PIXELS;
    reg clk = 0, rst = 1;
    always #5 clk = ~clk;

    wire [10:0] width = W, height = H;
    reg [7:0] s_data;
    reg s_valid = 0, s_user = 0, s_last = 0, m_ready = 0;
    wire [7:0] m_data;
    wire m_valid, m_user, m_last, s_ready, framing_error;
    sobel_axis dut (.*);

    reg [7:0] image [0:N-1];
    function automatic integer p(input integer index);
        p = image[index];
    endfunction
    function automatic [7:0] expected(input integer i);
        integer x, y, gx, gy, mag;
        begin
            x = i % W;
            y = (i / W) % H;
            if (x == 0 || x == W-1 || y == 0 || y == H-1) expected = 0;
            else begin
                gx = p(i-W+1) - p(i-W-1) + 2*(p(i+1)-p(i-1)) + p(i+W+1) - p(i+W-1);
                gy = p(i+W-1) - p(i-W-1) + 2*(p(i+W)-p(i-W)) + p(i+W+1) - p(i-W+1);
                mag = (gx < 0 ? -gx : gx) + (gy < 0 ? -gy : gy);
                expected = mag > 255 ? 255 : mag;
            end
        end
    endfunction

    integer sent = 0, seen = 0, gaps = 0, stalls = 0, seed = 617;
    reg [9:0] held;
    reg blocked = 0, accepted;
    initial begin
        seed = $urandom(seed);
        for (integer i = 0; i < N; i = i + 1) image[i] = $urandom;
        repeat (3) @(negedge clk);
        rst = 0;
        while (seen < N) begin
            if (!s_valid && sent < N) begin
                s_valid = ($urandom % 4) != 0;
                s_user = sent % PIXELS == 0;
                s_last = sent % W == W-1;
                s_data = image[sent];
                if (!s_valid) gaps = gaps + 1;
            end
            m_ready = ($urandom % 8) < 3;
            @(posedge clk);
            if (framing_error !== 0) $fatal(1, "framing error at input %0d", sent);
            if (blocked && {m_valid, m_data, m_user, m_last} !== {1'b1, held})
                $fatal(1, "output changed while stalled at pixel %0d", seen);
            blocked = m_valid && !m_ready;
            held = {m_data, m_user, m_last};
            if (blocked) stalls = stalls + 1;
            if (m_valid && m_ready) begin
                if (m_user !== (seen % PIXELS == 0) || m_last !== (seen % W == W-1))
                    $fatal(1, "bad SOF/EOL at pixel %0d", seen);
                if (m_data !== expected(seen))
                    $fatal(1, "pixel %0d got %0d expected %0d", seen, m_data, expected(seen));
                seen = seen + 1;
            end
            accepted = s_valid && s_ready;
            @(negedge clk);
            if (accepted) begin sent = sent + 1; s_valid = 0; end
        end
        if (sent != N || !gaps || !stalls) $fatal(1, "incomplete coverage");
        m_ready = 1;
        repeat (8) begin
            @(posedge clk);
            if (m_valid !== 0) $fatal(1, "extra output");
        end
        $display("PASS 4 frames, %0d pixels, %0d source gaps, %0d sink stalls", seen, gaps, stalls);
        $finish;
    end
    initial #2000000 $fatal(1, "timeout");
endmodule
