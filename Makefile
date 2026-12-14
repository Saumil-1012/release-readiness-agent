PY := .venv/bin/python
DOCKER := $(shell command -v docker 2>/dev/null || echo $(HOME)/.docker/bin/docker)

.PHONY: cloud-init cloud-plan cloud-registry cloud-push cloud-apply cloud-env cloud-destroy setup test generate check-requirements runner-image worker-image workers execute faults dev decide evaluate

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

worker-image:     ## build the Phase 4 test worker (broker binary + pytest in one image)
	$(DOCKER) build -q -t rra-worker:dev -f docker/worker.Dockerfile .

workers: worker-image ## execute + faults in the worker image, no network: make workers RUN=runs/<folder>
	$(PY) -m rra.cli workers --run $(RUN)

decide:           ## a human approves or rejects a run: make decide RUN=runs/<folder>
	$(PY) -m rra.cli decide --run $(RUN)

evaluate:         ## score runs against the answer key: make evaluate RUNS="runs/a runs/b"
	$(PY) -m rra.cli evaluate $(foreach r,$(RUNS),--run $(r))

# ---------------------------------------------------------------- Phase 4: AWS (costs money: ask first)
TF := terraform -chdir=infra
TAG ?= $(shell git describe --always --dirty)
REGION := eu-north-1

cloud-init:       ## download the Terraform AWS provider (free)
	$(TF) init -input=false

cloud-plan:       ## show what would be created (free, needs AWS login)
	$(TF) plan -input=false -var deploy_runtime=true -var image_tag=$(TAG)

cloud-registry:   ## step 1: network, bucket, ECR, roles (starts the hourly endpoint cost)
	$(TF) apply -input=false -var deploy_runtime=false -var image_tag=$(TAG)

cloud-push: worker-image ## build the ARM64 agent image and push both images, tag = git commit
	$(DOCKER) build -q -t rra-agent:dev -f docker/agent.Dockerfile .
	aws ecr get-login-password --region $(REGION) | $(DOCKER) login --username AWS --password-stdin $$($(TF) output -raw agent_repository_url | cut -d/ -f1)
	$(DOCKER) tag rra-agent:dev $$($(TF) output -raw agent_repository_url):$(TAG)
	$(DOCKER) tag rra-worker:dev $$($(TF) output -raw worker_repository_url):$(TAG)
	$(DOCKER) push -q $$($(TF) output -raw agent_repository_url):$(TAG)
	$(DOCKER) push -q $$($(TF) output -raw worker_repository_url):$(TAG)

cloud-apply:      ## step 2: ECS task definition + AgentCore agent for the pushed images
	$(TF) apply -input=false -var deploy_runtime=true -var image_tag=$(TAG)

cloud-env:        ## write .env.cloud for the rra cloud-* commands
	$(TF) output -raw env > .env.cloud

cloud-destroy:    ## DELETE everything in AWS (stops all costs)
	$(TF) destroy -input=false -var deploy_runtime=true -var image_tag=$(TAG)
