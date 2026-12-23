# The multi-agent-loop course creator on Strands Agents, generated from the YAML specs of
# multi-agent-loop-agents-cli: specs/ -> build/ -> Cloud Run.

TRIALS ?= 1
TARGET ?= local
FROM ?=
PROMPT ?= Create a course about the history of coffee.

LOOPGEN := python3 -m loopgen

.PHONY: all help sync lock install lint test test-image check plan diff generate apply up up-docker ask eval destroy clean

all: help

help:
	@echo "make sync        copy specs/ from multi-agent-loop-agents-cli (FROM=../checkout for a local one)"
	@echo "make plan        what generate and apply would change"
	@echo "make diff        plan, with a unified diff of every changed file"
	@echo "make generate    specs/ -> build/"
	@echo "make up-docker   run the four agents on 8301-8304 in the images the deploy uses"
	@echo "make up          the same with python3"
	@echo "make ask         one prompt through the orchestrator (TARGET=local|cloud, PROMPT=...)"
	@echo "make eval        the specs' eval cases on each leaf (TARGET=local|cloud, TRIALS=n)"
	@echo "make apply       generate, deploy the services that changed (private), grant run.invoker"
	@echo "make destroy     delete the Cloud Run services recorded in state/"
	@echo "make install     what loopgen, make up and the tests need, into python3"
	@echo "make lock        resolve loopgen/template/requirements.txt again (needs uv)"
	@echo "make lint        ruff"
	@echo "make test        offline: renderer, and the pipeline over A2A with a scripted model"
	@echo "make test-image  the pipeline tests inside the image, on its pinned Strands"
	@echo "make check       lint, test, specs/ matches its lock, build/ matches specs/"

sync:
	$(LOOPGEN) sync $(if $(FROM),--from $(FROM))

lock:
	cd loopgen/template && uv pip compile -q --upgrade --python-version 3.14 --no-header --no-annotate requirements.in -o requirements.txt

# The strands extras pin a2a-sdk<0.4 and google-genai<3, which would downgrade a machine that also
# has google-adk. If the imports already work, install nothing; else use make up-docker on such a machine.
install:
	python3 -c "import yaml, uvicorn, strands.multiagent.a2a, strands.models.gemini" || python3 -m pip install pyyaml -r loopgen/template/requirements.in

lint:
	ruff check .
	ruff format --check .
	@echo "lint OK"

test:
	python3 -m unittest discover -s tests -t .
	@echo "test OK"

test-image: generate
	docker build -q -t loopgen-test build/researcher
	docker run --rm -v $(CURDIR):/repo:ro -w /repo -e PYTHONDONTWRITEBYTECODE=1 loopgen-test python3 -m unittest tests.test_pipeline tests.test_leaf

check: lint test
	$(LOOPGEN) check

plan:
	$(LOOPGEN) plan

diff:
	$(LOOPGEN) plan --diff

generate:
	$(LOOPGEN) generate

up:
	$(LOOPGEN) up

up-docker:
	$(LOOPGEN) up --docker

ask:
	$(LOOPGEN) ask --target $(TARGET) "$(PROMPT)"

eval:
	$(LOOPGEN) eval --target $(TARGET) --trials $(TRIALS)

apply:
	$(LOOPGEN) apply

destroy:
	$(LOOPGEN) destroy

clean:
	rm -rf .loopgen .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
