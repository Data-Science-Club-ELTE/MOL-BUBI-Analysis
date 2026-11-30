.PHONY: install test lint format fixtures population station-sensitivity dashboard measure-dashboard measure-routing run-pipeline scenarios routes traceability-report clean

VENV = .venv
PYTHON = $(VENV)/bin/python
UV = uv

install:
	$(UV) venv $(VENV)
	$(UV) pip install -e ".[dev]"

fixtures:
	$(PYTHON) scripts/generate_fixtures.py

population:
	$(PYTHON) scripts/clip_population.py
	$(PYTHON) scripts/build_population.py

station-sensitivity:
	$(PYTHON) scripts/station_selection_sensitivity.py

test:
	$(PYTHON) -m pytest tests/ -v

lint:
	$(PYTHON) -m ruff check .

format:
	$(PYTHON) -m ruff format .

run-pipeline:
	$(PYTHON) scripts/run_pipeline.py $(PIPELINE_ARGS)

scenarios:
	$(PYTHON) scripts/run_scenarios.py $(SCENARIO_ARGS)

routes:
	$(PYTHON) scripts/build_routes.py $(ROUTES_ARGS)

traceability-report:
	$(PYTHON) scripts/generate_traceability_report.py

dashboard:
	$(PYTHON) -m streamlit run src/bubi/dashboard/app.py

measure-dashboard:
	$(PYTHON) scripts/measure_dashboard_load.py $(MEASURE_ARGS)

measure-routing:
	$(PYTHON) scripts/measure_routing_performance.py $(ROUTING_ARGS)

clean:
	rm -rf $(VENV) .pytest_cache .ruff_cache __pycache__ build dist *.egg-info
