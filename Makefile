.PHONY: up down migrate seed test shadow-replay lint

up:
	docker compose up -d

down:
	docker compose down

migrate:
	alembic upgrade head

seed:
	python -m dispatch.seed.generate --days 1 --loads-per-day 150

seed-week:
	python -m dispatch.seed.generate --days 7 --loads-per-day 150

test:
	pytest -q

shadow-replay: seed-week
	python scripts/shadow_replay_demo.py
