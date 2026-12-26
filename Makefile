# Developer entry points. clickduet itself needs no build: bin/clickduet is the whole tool.
#
#   make lint               syntax of the tool and the scripts; shellcheck if it is installed
#   make test               all failure scenarios (two nodes, four containers, on this machine)
#   make test T="s01 s06"   only these scenarios
#   make routing            the answers of `serve`, and HAProxy between a client and two nodes
#   make compare            compare two voting Keepers with one voter and a learner
#   make probes             the Keeper probes behind the design (s00)
#   make clean              list retained runs, then use make clean RUN=<run-id>
#
# The runtime is Podman, or Docker where there is no Podman; CLICKDUET_RUNTIME=docker forces Docker.

SHELL := /bin/bash
SCRIPTS := $(wildcard test/*.sh) $(wildcard test/probes/*.sh)

.PHONY: lint unit test probes clean compare routing

lint:
	python3 -m py_compile bin/clickduet examples/stop-quadlet.py test/test_quadlet_stop.py
	@for f in $(SCRIPTS); do echo "bash -n $$f"; bash -n "$$f" || exit 1; done
	@if command -v shellcheck >/dev/null 2>&1; then \
	  echo "shellcheck -S warning $(SCRIPTS)"; shellcheck -S warning $(SCRIPTS); \
	elif [ -n "$(STRICT)" ]; then \
	  echo "shellcheck not found (STRICT is set)" >&2; exit 1; \
	else \
	  echo "shellcheck not found: skipped"; \
	fi

unit:
	python3 -B test/test_replay.py
	python3 test/test_launch.py
	python3 test/test_verify.py
	python3 test/test_operations.py
	python3 test/test_promotion.py
	python3 -B test/test_network.py
	python3 test/test_quadlet_stop.py
	python3 test/test_rejoin.py
	python3 test/test_sandbox.py
	python3 -B test/test_serve.py
	python3 -B test/test_routing_examples.py
	python3 test/test_votes.py

compare:
	test/probes/keeper-learner.sh compare

test: unit
	test/scenarios.sh $(T)

routing:
	test/routing.sh

probes:
	test/probes/keeper-learner.sh

clean:
	python3 test/sandbox.py clean
