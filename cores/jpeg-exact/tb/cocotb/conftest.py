# The test_*.py files next to this are cocotb test modules (run inside the simulator
# by run_all.py / test_runner.py), not pytest tests.
collect_ignore = ['test_dct.py', 'test_quant.py', 'test_symbols.py', 'test_scan.py',
                  'test_strip_reader.py', 'test_rgb2ycc.py', 'test_top_small.py']
