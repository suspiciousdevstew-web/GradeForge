PYTHON ?= .venv/bin/python
export PYTHONDONTWRITEBYTECODE = 1

.PHONY: help run test lint clean app pkg benchmark

help:
	@echo "make run      - start the web UI (http://127.0.0.1:3000)"
	@echo "make benchmark - run ground-truth per-question accuracy benchmark"
	@echo "make test     - run the unit tests against an isolated temp data dir"
	@echo "make lint     - ruff correctness checks (pip install -r requirements-dev.txt)"
	@echo "make app      - build build/macos/GradeForge.app"
	@echo "make pkg      - build app + versioned .pkg in dist/ and install to /Applications"
	@echo "make clean    - remove caches and build output"

run:
	$(PYTHON) -B run.py

benchmark:
	$(PYTHON) -B scripts/run_accuracy_benchmark.py

test:
	$(PYTHON) -B -m unittest discover -s tests -t .

lint:
	$(PYTHON) -m ruff check gradeforge tests scripts run.py packaging

app:
	$(PYTHON) -B packaging/build_macos_app.py

pkg:
	$(PYTHON) -B packaging/build_macos_app.py --create-pkg --install-applications

clean:
	find . -path ./.venv -prune -o -name __pycache__ -type d -exec rm -rf {} +
	rm -rf build .pytest_cache .ruff_cache
