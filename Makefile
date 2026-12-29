PYTHON ?= python3

.PHONY: help list test rtl demo integration verify
help:
	@echo "make list          Show the RTL entry points"
	@echo "make test          Validate the project and run portable Sobel tests"
	@echo "make rtl           Elaborate each RTL core separately with Verilator"
	@echo "make demo          Verify Sobel + CCL on the example board and write a CSV and PNGs"
	@echo "make integration   Test the Sobel to CCL pipeline and its failure paths"
	@echo "make verify        Run test, rtl, integration and demo in order"
	@echo "make dist          Archive the current committed suite under dist/"

list:
	$(PYTHON) scripts/check_rtl.py --list

test:
	$(PYTHON) -m pytest -q -ra tests

rtl:
	$(PYTHON) scripts/check_rtl.py

demo:
	$(PYTHON) integration/sobel_ccl.py

integration:
	$(PYTHON) -m pytest -q -ra integration

# Run sequentially so two jobs never rebuild the CCL harness in the same directory.
verify:
	$(MAKE) test
	$(MAKE) rtl
	$(MAKE) integration
	$(MAKE) demo

.PHONY: dist
dist:
	mkdir -p dist
	git archive --format=zip --prefix=fpga-opencv-vision-accelerator/ -o dist/fpga-opencv-vision-accelerator.zip HEAD
