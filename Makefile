PYTHON ?= python3

.PHONY: help list test rtl demo integration verify
help:
	@echo "make list          Show the RTL entry points"
	@echo "make test          Validate the project and run portable Sobel tests"
	@echo "make rtl           Elaborate each RTL core separately with Verilator"
	@echo "make demo          Verify Sobel + CCL on the example board and write a CSV and PNGs"
	@echo "make integration   Test the Sobel to CCL pipeline and its failure paths"
	@echo "make verify        Run test, rtl, integration and demo in order"
	@echo "make platform      Run core checks, all five pipelines, benchmark and classifiers"
	@echo "make board-sim     Verify the iCEBreaker VGA design in simulation"
	@echo "make icebreaker    Build and time the iCEBreaker VGA design with five seeds"
	@echo "make ecp5          Route the inspection top on a generic ECP5 with three seeds"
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

.PHONY: pipelines benchmark board-sim icebreaker ecp5 platform
pipelines:
	$(PYTHON) -m sdk all

benchmark: pipelines
	$(PYTHON) benchmarks/report.py

board-sim:
	bash boards/icebreaker.sh sim

icebreaker:
	bash boards/icebreaker.sh build

ecp5:
	bash boards/ecp5.sh

platform:
	$(MAKE) verify
	$(MAKE) benchmark
	$(MAKE) classification
	$(MAKE) camera-inspection
	$(MAKE) video-test

.PHONY: camera-inspection classification video-test hardware showcase
camera-inspection:
	bash pipelines/camera_inspection/test.sh

classification:
	bash pipelines/classification/test.sh

video-test:
	bash verification/test_video.sh
	bash verification/test_dma.sh

hardware:
	$(MAKE) ecp5
	$(MAKE) icebreaker
	$(MAKE) board-sim
	$(PYTHON) benchmarks/hardware.py

showcase:
	$(PYTHON) demos/export.py
