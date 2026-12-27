.PHONY: clean lint test coverage coverage-badge benchmark benchmark-real check wheel pyinstaller vscode release all

clean:
	rm -rf build/ dist/ *.egg-info coverage.xml htmlcov/ plugins/vscode/dist/

lint:
	ruff check deep_coder/ tests/ benchmarks/ scripts/

test:
	python -m pytest tests/ -q

coverage:
	python -m pytest --cov --cov-report=xml --cov-report=term-missing -q

coverage-badge: coverage
	python scripts/generate_badge.py

benchmark:
	python benchmarks/compare.py

benchmark-real:
	python benchmarks/compare.py --suite real

check: lint test
	if [ "$$(uname -s)" = Linux ]; then python scripts/smoke_cli.py; fi
	python scripts/check_version.py
	python scripts/benchmark_report.py
	python benchmarks/compare.py > /dev/null
	python benchmarks/compare.py --suite real --variants auto > /dev/null
	python benchmarks/compare.py --suite locate --variants auto > /dev/null

wheel:
	python -m build

pyinstaller:
	pyinstaller deep_coder.spec

vscode:
	cd plugins/vscode && npm ci --ignore-scripts && npm run lint && npm test && npm run compile && npm run package

release:
	./scripts/release.sh $(V)

all: check wheel pyinstaller vscode
