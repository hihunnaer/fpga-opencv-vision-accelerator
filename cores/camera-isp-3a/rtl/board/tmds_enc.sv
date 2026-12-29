// DVI 1.0 TMDS encoder (8b/10b with DC balance, control tokens during blanking).
// One output symbol per pixel clock; registered output.
module tmds_enc (
    input  logic       clk,
    input  logic       rst,
    input  logic       de,          // data enable (active video)
    input  logic [7:0] d,
    input  logic [1:0] c,           // {c1, c0} control (sync) during blanking
    output logic [9:0] q
);
    function automatic [3:0] ones8(input logic [7:0] v);
        integer i;
        ones8 = 4'd0;
        for (i = 0; i < 8; i = i + 1) ones8 = ones8 + {3'd0, v[i]};
    endfunction

    logic [3:0] n1d;
    logic       xnor_m;
    logic [8:0] qm;
    assign n1d    = ones8(d);
    assign xnor_m = (n1d > 4'd4) || (n1d == 4'd4 && !d[0]);
    integer k;
    logic [8:0] t;
    always_comb begin
        t = 9'd0;
        t[0] = d[0];
        for (k = 1; k < 8; k = k + 1)
            t[k] = xnor_m ? ~(t[k-1] ^ d[k]) : (t[k-1] ^ d[k]);
        t[8] = !xnor_m;
    end
    assign qm = t;

    logic signed [4:0] n1q, n0q, diff;   // ones / zeros of qm[7:0]
    assign n1q  = $signed({1'b0, ones8(qm[7:0])});
    assign n0q  = 5'sd8 - n1q;
    assign diff = n1q - n0q;              // N1 - N0
    logic signed [5:0] cnt;               // running disparity
    logic signed [5:0] d6;
    assign d6 = {diff[4], diff};          // sign-extended (no size casts: Yosys 0.33 subset)

    always_ff @(posedge clk) begin
        if (rst) begin
            q <= 10'd0; cnt <= '0;
        end else if (!de) begin
            cnt <= '0;
            case (c)
                2'b00:   q <= 10'b1101010100;
                2'b01:   q <= 10'b0010101011;
                2'b10:   q <= 10'b0101010100;
                default: q <= 10'b1010101011;
            endcase
        end else if (cnt == 0 || diff == 0) begin
            q <= {~qm[8], qm[8], qm[8] ? qm[7:0] : ~qm[7:0]};
            cnt <= qm[8] ? cnt + d6 : cnt - d6;
        end else if ((cnt > 0 && diff > 0) || (cnt < 0 && diff < 0)) begin
            q <= {1'b1, qm[8], ~qm[7:0]};
            cnt <= cnt + {4'd0, qm[8], 1'b0} - d6;
        end else begin
            q <= {1'b0, qm[8], qm[7:0]};
            cnt <= cnt - {4'd0, !qm[8], 1'b0} + d6;
        end
    end
endmodule
