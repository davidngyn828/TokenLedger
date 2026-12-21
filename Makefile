PY := backend/.venv/bin/python

.PHONY: venv up down migrate generate seed ingest forecast backtest alerts test

venv:
	python3.12 -m venv backend/.venv
	$(PY) -m pip install -q -U pip
	$(PY) -m pip install -q -e "backend[dev]"

up:
	docker compose up -d db

down:
	docker compose down

migrate:
	cd backend && .venv/bin/python -m app.migrate

generate:
	cd backend && .venv/bin/python -m app.synth generate --out ../data/raw

seed:
	cd backend && .venv/bin/python -m app.seed

ingest:  ## needs `make generate` + `docker compose up -d mock-vendors`
	cd backend && .venv/bin/python -m app.ingest --vendor all

forecast:
	cd backend && .venv/bin/python -m app.forecasting forecast

backalerts:
	cd backend && .venv/bin/python -m app.detectors

test:
	cd backend && .venv/bin/python -m app.forecasting backtest --scopes ORG VENDOR TEAM

test:
	cd backend && .venv/bin/python -m pytest -q
