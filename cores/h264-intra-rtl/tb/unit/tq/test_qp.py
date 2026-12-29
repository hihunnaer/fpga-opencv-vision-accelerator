"""h264_chroma_qp / h264_qp_divmod: exhaustive over the 6-bit input."""
import cocotb

from tqutil import G, Checker, settle


@cocotb.test()
async def qp_exhaustive(dut):
    name = dut._name
    ck = Checker(dut, name)
    for qp in range(64):
        dut.qp.value = qp
        await settle()
        if name == "h264_chroma_qp":
            ck.eq(dut.qpc.value.to_unsigned(), G.chroma_qp(qp), qp)
        else:
            ck.eq((dut.div6.value.to_unsigned(), dut.mod6.value.to_unsigned()), (qp // 6, qp % 6), qp)
    ck.report()
