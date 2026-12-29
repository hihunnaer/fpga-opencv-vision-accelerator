# Docs stage: figures rendered from RTL output, measured trade-offs, doc presence check.
SHELL := /bin/bash
ROOT  ?= $(CURDIR)
PY    ?= $(ROOT)/.venv/bin/python
.PHONY: docs
docs:
	@rc=0; \
	$(PY) $(ROOT)/scripts/rtl_figures.py || rc=1; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/tradeoffs.mk tradeoffs || rc=1; \
	$(PY) $(ROOT)/scripts/check_docs.py || rc=1; \
	exit $$rc
