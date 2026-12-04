PY ?= python3
VENV := .venv
BIN := $(VENV)/bin
PORT ?= 8080
PROFILE ?= reference
export GPUAAS_PROFILE := $(PROFILE)
export PROFILE

.PHONY: venv run-sim run-live test generate install deploy deploy-sim

venv:
	$(PY) -m venv $(VENV) && $(BIN)/pip install -q -r app/requirements.txt pytest httpx

run-sim:            ## Control Center with the built-in simulator
	cd app/backend && MODE=simulation ../../$(BIN)/uvicorn main:app --port $(PORT)

run-live:           ## Control Center against your current kubeconfig context
	cd app/backend && MODE=live ../../$(BIN)/uvicorn main:app --port $(PORT)

test:
	$(BIN)/python -m pytest app/tests -q

generate:           ## re-render platform/generated/<profile>/ from app/config/profiles/*
	$(BIN)/python platform/generate.py

install:            ## full platform install on the logged-in cluster
	./platform/install.sh all

deploy:
	./deploy/deploy.sh

deploy-sim:
	SIM=1 ./deploy/deploy.sh
