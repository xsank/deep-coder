.PHONY: clean lint test coverage coverage-badge benchmark check wheel pyinstaller vscode publish release all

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

check: lint test
	if [ "$$(uname -s)" = Linux ]; then python scripts/smoke_cli.py; fi
	python scripts/check_version.py
	python benchmarks/compare.py > /dev/null

wheel:
	python -m build

pyinstaller:
	pyinstaller deep_coder.spec

vscode:
	cd plugins/vscode && npm ci --ignore-scripts && npm run lint && npm test && npm run compile && npm run package

publish: wheel
	twine upload dist/deep_coder_cli-*.whl dist/deep_coder_cli-*.tar.gz

release:
	./scripts/release.sh $(V)

all: check wheel pyinstaller vscode
