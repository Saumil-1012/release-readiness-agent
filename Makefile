PY := .venv/bin/python
DOCKER := $(shell command -v docker 2>/dev/null || echo $(HOME)/.docker/bin/docker)

.PHONY: setup test generate check-requirements runner-image execute faults dev decide evaluate

setup:            ## create venv and install
	python3.12 -m venv .venv && .venv/bin/pip install -q -e .

test:             ## unit tests: no model, no API key, no Docker
	$(PY) -m pytest -q

check-requirements: ## validate requirements file against the VSS catalogue
	$(PY) -m rra.cli check-requirements

generate:         ## generate tests for the dev split (needs a model)
	$(PY) -m rra.cli generate --split dev

runner-image:     ## build the locked-down image that runs generated tests
	$(DOCKER) build -q -t rra-runner:dev -f docker/runner.Dockerfile .

execute: runner-image ## run tests of an existing run in Docker: make execute RUN=runs/<folder>
	$(PY) -m rra.cli execute --run $(RUN)

dev: runner-image ## ONE COMMAND: generate + run + faults + report for the dev split (uses the model)
	$(PY) -m rra.cli all --split dev

faults: runner-image ## run passing tests under every injected fault: make faults RUN=runs/<folder>
	$(PY) -m rra.cli faults --run $(RUN)

decide:           ## a human approves or rejects a run: make decide RUN=runs/<folder>
	$(PY) -m rra.cli decide --run $(RUN)

evaluate:         ## score runs against the answer key: make evaluate RUNS="runs/a runs/b"
	$(PY) -m rra.cli evaluate $(foreach r,$(RUNS),--run $(r))
