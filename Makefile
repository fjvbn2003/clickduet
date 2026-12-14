# Developer entry points. clickduet itself needs no build: bin/clickduet is the whole tool.
#
#   make lint               syntax of the tool and the scripts; shellcheck if it is installed
#   make test               all failure scenarios (two nodes, four containers, on this machine)
#   make test T="s01 s06"   only these scenarios
#   make probes             the Keeper probes behind the design (s00)
#   make clean              remove what an interrupted test run left behind
#
# The runtime is Podman, or Docker where there is no Podman; CLICKDUET_RUNTIME=docker forces Docker.

SHELL := /bin/bash
SCRIPTS := $(wildcard test/*.sh) $(wildcard test/probes/*.sh)

.PHONY: lint unit test probes clean

lint:
	python3 -m py_compile bin/clickduet
	@for f in $(SCRIPTS); do echo "bash -n $$f"; bash -n "$$f" || exit 1; done
	@if command -v shellcheck >/dev/null 2>&1; then \
	  echo "shellcheck -S warning $(SCRIPTS)"; shellcheck -S warning $(SCRIPTS); \
	elif [ -n "$(STRICT)" ]; then \
	  echo "shellcheck not found (STRICT is set)" >&2; exit 1; \
	else \
	  echo "shellcheck not found: skipped"; \
	fi

unit:
	python3 test/test_operations.py

test: unit
	test/scenarios.sh $(T)

probes:
	test/probes/keeper-learner.sh

# Only the rig's own containers (cd-a, cd-b and their Keepers), volumes, networks and work directory.
clean:
	@. test/lib.sh && rig_down && echo "removed the test containers, volumes and networks"
	rm -rf .work bin/__pycache__
