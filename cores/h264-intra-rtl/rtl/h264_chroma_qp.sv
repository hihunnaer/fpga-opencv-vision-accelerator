// h264_chroma_qp: QPc from QPy (chroma_qp_index_offset = 0), golden chroma_qp().
// qp > 51 is clamped to 51 first (golden: min(max(qp,0),51)).
module h264_chroma_qp (
    input  logic [5:0] qp,
    output logic [5:0] qpc
);
    always_comb begin
        case (qp)
            6'd30: qpc = 6'd29;
            6'd31: qpc = 6'd30;
            6'd32: qpc = 6'd31;
            6'd33: qpc = 6'd32;
            6'd34: qpc = 6'd32;
            6'd35: qpc = 6'd33;
            6'd36: qpc = 6'd34;
            6'd37: qpc = 6'd34;
            6'd38: qpc = 6'd35;
            6'd39: qpc = 6'd35;
            6'd40: qpc = 6'd36;
            6'd41: qpc = 6'd36;
            6'd42: qpc = 6'd37;
            6'd43: qpc = 6'd37;
            6'd44: qpc = 6'd37;
            6'd45: qpc = 6'd38;
            6'd46: qpc = 6'd38;
            6'd47: qpc = 6'd38;
            6'd48, 6'd49, 6'd50, 6'd51: qpc = 6'd39;
            default: qpc = (qp > 6'd51) ? 6'd39 : qp;
        endcase
    end
endmodule
