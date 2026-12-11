.PHONY: install test lint docs workflows demo serve

install:
	pip install -e ".[dev]"

test:
	pytest

lint:
	ruff check src tests n8n && ruff format --check src tests n8n

docs:
	opsagents docs

workflows:
	python n8n/build_workflows.py

demo:
	opsagents demo

serve:
	opsagents serve
