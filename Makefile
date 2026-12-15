# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

SHELL=/bin/bash

.DEFAULT_GOAL := default

.PHONY: clean build test

VERSION = "0.0.1"

default: all ## Default target is all.

help: ## display this help.
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make \033[36m<target>\033[0m\n"} /^[a-zA-Z_-]+:.*?##/ { printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2 } /^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) } ' $(MAKEFILE_LIST)

all: clean dev ## Clean Install and Build

install:
	pip install .

dev:
	pip install ".[test,lint,typing]"

build:
	pip install build
	python -m build .

clean: ## remove what a build leaves
	rm -rf dist build *.egg-info
	find . -name __pycache__ -not -path './docs/node_modules/*' -prune -exec rm -rf {} +

test: ## Run tests
	python -m pytest tests/ -v

check: ## Say what a configuration serves. Usage: make check CONFIG=agent-server.yaml
	agent-server site check --config $(CONFIG)

proxy: ## Run the proxy in front of a site. Usage: make proxy CONFIG=agent-server.yaml
	agent-server proxy --config $(CONFIG)

build-docker:
	docker buildx build --platform linux/amd64,linux/arm64 -t datalayer/agent-server:${VERSION} .
	docker image tag datalayer/agent-server:${VERSION} datalayer/agent-server:latest

start-docker: ## Run the proxy image. Usage: make start-docker CONFIG=/abs/path/agent-server.yaml
	docker run -i --rm \
	  -v $(CONFIG):/etc/agent-server/agent-server.yaml:ro \
	  -e AGENT_SERVER_CONFIG=/etc/agent-server/agent-server.yaml \
	  -p 8770:8770 \
	  datalayer/agent-server:latest

pull-docker:
	docker image pull datalayer/agent-server:latest

push-docker:
	docker push datalayer/agent-server:${VERSION}
	docker push datalayer/agent-server:latest

publish-pypi: ## build the PyPI package and say how to upload it
	rm -rf dist build && \
		python -m build
	@exec echo
	@exec echo twine upload ./dist/*-py3-none-any.whl
	@exec echo
	@exec echo https://pypi.org/project/datalayer-agent-server/#history
