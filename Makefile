.PHONY: test gate report eval demo clean

PYTHON ?= python3

test:
	$(PYTHON) -m unittest discover -s tests -v

gate:
	$(PYTHON) -m agent_replay.cli test

report eval:
	$(PYTHON) evals/run_report.py

demo:
	bash scripts/demo.sh

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -f agent_replay.db
