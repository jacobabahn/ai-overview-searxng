.PHONY: check demo integration integration-up integration-browser integration-other integration-down

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run ty check
	uv run pytest -q
	node --test tests/browser/*.test.js

demo:
	uv run python -m ai_overview.demo

integration: integration-browser integration-other

integration-up:
	docker compose -f compose.test.yml up -d

# With -j2, each group starts with a check that waits for SearXNG's health endpoint.
integration-browser: integration-up
	uv run python tests/integration/browser_check.py

integration-other: integration-up
	uv run python tests/integration/limit_check.py
	uv run python tests/integration/markdown_check.py
	uv run python tests/integration/busy_check.py
	uv run python tests/integration/container_check.py

integration-down:
	docker compose -f compose.test.yml down -v
