.PHONY: install test selfcheck run-local up down logs smoke ps clean verify report

install:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -e ".[dev]"

test:
	.venv/bin/python -m pytest

selfcheck:
	.venv/bin/ilde selfcheck

run-local:
	.venv/bin/ilde init-db
	.venv/bin/ilde run-once --no-search

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

smoke:
	./scripts/smoke_server.sh http://localhost:$${ILDE_API_PORT_PUBLISH:-8080}

verify:
	./scripts/verify_stack.sh http://localhost:$${ILDE_API_PORT_PUBLISH:-8080}

report:
	.venv/bin/ilde report

up-crawler:
	docker compose --profile crawler up -d --build

up-ai:
	docker compose --profile ai up -d
