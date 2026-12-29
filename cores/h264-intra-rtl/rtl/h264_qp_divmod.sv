// h264_qp_divmod: qp/6 and qp%6 for qp in 0..63 (legal 0..51).
// Purely combinational, small case table (no divider).
module h264_qp_divmod (
    input  logic [5:0] qp,
    output logic [3:0] div6,
    output logic [2:0] mod6
);
    // qp -> {qp/6, qp%6} as a 64-entry ROM (qp 52..63 extrapolated)
    function automatic logic [6:0] qp_dm(input logic [5:0] q);
        case (q)
            6'd0: qp_dm = {4'd0, 3'd0}; 6'd1: qp_dm = {4'd0, 3'd1}; 6'd2: qp_dm = {4'd0, 3'd2};
            6'd3: qp_dm = {4'd0, 3'd3}; 6'd4: qp_dm = {4'd0, 3'd4}; 6'd5: qp_dm = {4'd0, 3'd5};
            6'd6: qp_dm = {4'd1, 3'd0}; 6'd7: qp_dm = {4'd1, 3'd1}; 6'd8: qp_dm = {4'd1, 3'd2};
            6'd9: qp_dm = {4'd1, 3'd3}; 6'd10: qp_dm = {4'd1, 3'd4}; 6'd11: qp_dm = {4'd1, 3'd5};
            6'd12: qp_dm = {4'd2, 3'd0}; 6'd13: qp_dm = {4'd2, 3'd1}; 6'd14: qp_dm = {4'd2, 3'd2};
            6'd15: qp_dm = {4'd2, 3'd3}; 6'd16: qp_dm = {4'd2, 3'd4}; 6'd17: qp_dm = {4'd2, 3'd5};
            6'd18: qp_dm = {4'd3, 3'd0}; 6'd19: qp_dm = {4'd3, 3'd1}; 6'd20: qp_dm = {4'd3, 3'd2};
            6'd21: qp_dm = {4'd3, 3'd3}; 6'd22: qp_dm = {4'd3, 3'd4}; 6'd23: qp_dm = {4'd3, 3'd5};
            6'd24: qp_dm = {4'd4, 3'd0}; 6'd25: qp_dm = {4'd4, 3'd1}; 6'd26: qp_dm = {4'd4, 3'd2};
            6'd27: qp_dm = {4'd4, 3'd3}; 6'd28: qp_dm = {4'd4, 3'd4}; 6'd29: qp_dm = {4'd4, 3'd5};
            6'd30: qp_dm = {4'd5, 3'd0}; 6'd31: qp_dm = {4'd5, 3'd1}; 6'd32: qp_dm = {4'd5, 3'd2};
            6'd33: qp_dm = {4'd5, 3'd3}; 6'd34: qp_dm = {4'd5, 3'd4}; 6'd35: qp_dm = {4'd5, 3'd5};
            6'd36: qp_dm = {4'd6, 3'd0}; 6'd37: qp_dm = {4'd6, 3'd1}; 6'd38: qp_dm = {4'd6, 3'd2};
            6'd39: qp_dm = {4'd6, 3'd3}; 6'd40: qp_dm = {4'd6, 3'd4}; 6'd41: qp_dm = {4'd6, 3'd5};
            6'd42: qp_dm = {4'd7, 3'd0}; 6'd43: qp_dm = {4'd7, 3'd1}; 6'd44: qp_dm = {4'd7, 3'd2};
            6'd45: qp_dm = {4'd7, 3'd3}; 6'd46: qp_dm = {4'd7, 3'd4}; 6'd47: qp_dm = {4'd7, 3'd5};
            6'd48: qp_dm = {4'd8, 3'd0}; 6'd49: qp_dm = {4'd8, 3'd1}; 6'd50: qp_dm = {4'd8, 3'd2};
            6'd51: qp_dm = {4'd8, 3'd3}; 6'd52: qp_dm = {4'd8, 3'd4}; 6'd53: qp_dm = {4'd8, 3'd5};
            6'd54: qp_dm = {4'd9, 3'd0}; 6'd55: qp_dm = {4'd9, 3'd1}; 6'd56: qp_dm = {4'd9, 3'd2};
            6'd57: qp_dm = {4'd9, 3'd3}; 6'd58: qp_dm = {4'd9, 3'd4}; 6'd59: qp_dm = {4'd9, 3'd5};
            6'd60: qp_dm = {4'd10, 3'd0}; 6'd61: qp_dm = {4'd10, 3'd1}; 6'd62: qp_dm = {4'd10, 3'd2};
            6'd63: qp_dm = {4'd10, 3'd3};
            default: qp_dm = 7'd0;
        endcase
    endfunction

    assign {div6, mod6} = qp_dm(qp);
endmodule
