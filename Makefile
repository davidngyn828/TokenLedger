PY := backend/.venv/bin/python

.PHONY: venv up down migrate generate seed ingest forecast backtest alerts test web-install web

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

backtest:
	cd backend && .venv/bin/python -m app.forecasting backtest --scopes ORG VENDOR TEAM

alerts:
	cd backend && .venv/bin/python -m app.detectors

test:
	cd backend && .venv/bin/python -m pytest -q
	cd frontend && npm test --silent

web-install:
	cd frontend && npm ci

web:  ## dev server on :3000, proxies /api/* to the API on :8000
	cd frontend && API_URL=http://localhost:8000 npm run dev
