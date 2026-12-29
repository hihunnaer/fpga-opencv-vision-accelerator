# Module unit tests (included by the top-level Makefile via `include mk/*.mk`):
# haar_engine (NCOPY=1/2) vs golden vectors and haar_rsqrt vs the integer/double reference,
# with line coverage -> build/cov/unit_*.dat, report build/reports/unit_tests.md
UNIT_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)

.PHONY: unit

unit: rom
	cd $(UNIT_ROOT) && tests/unit/run_unit.sh
