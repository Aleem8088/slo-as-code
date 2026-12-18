# Targets used locally and by CI. Python tools come from the active environment
# (make install-dev); promtool runs from the pinned Prometheus image via Docker.
PYTHON ?= python
PROMETHEUS_IMAGE ?= prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c
PROMTOOL = docker run --rm -v "$(CURDIR):/work:ro" -w /work --entrypoint promtool $(PROMETHEUS_IMAGE)
COMPOSE = docker compose -f deploy/compose/docker-compose.yml
IMAGE ?= slo-as-code:dev

.PHONY: help install-dev lint fmt test generate check-generated promtool-check promtool-test promtool \
        image image-test demo demo-test demo-down schema ci print-prometheus-image

help:
	@echo "install-dev      install the package with dev tools (editable)"
	@echo "lint             ruff check, ruff format --check, mypy"
	@echo "fmt              ruff format + autofix"
	@echo "test             pytest with coverage"
	@echo "generate         regenerate rules/dashboards for examples/ and the promtool fixture"
	@echo "check-generated  fail if committed generated files are stale"
	@echo "promtool         promtool check rules + promtool test rules (needs Docker)"
	@echo "image            build the container image"
	@echo "demo             start Prometheus + Grafana + synthetic traffic"
	@echo "ci               everything CI runs except the demo"

install-dev:
	$(PYTHON) -m pip install -e ".[dev]"

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m mypy

fmt:
	$(PYTHON) -m ruff format .
	$(PYTHON) -m ruff check --fix .

test:
	$(PYTHON) -m pytest --cov --cov-report=term-missing

generate:
	$(PYTHON) -m slo_as_code generate examples --out generated
	$(PYTHON) -m slo_as_code generate tests/promtool/fixture.slo.yaml --out tests/promtool/generated --no-dashboards

check-generated:
	$(PYTHON) -m slo_as_code generate examples --out generated --check
	$(PYTHON) -m slo_as_code generate tests/promtool/fixture.slo.yaml --out tests/promtool/generated --no-dashboards --check

schema:
	$(PYTHON) -m slo_as_code schema > schema/slo-spec.v1.json

promtool-check:
	$(PROMTOOL) check rules --lint=all --lint-fatal generated/rules/*.rules.yaml tests/promtool/generated/rules/*.rules.yaml

promtool-test:
	$(PROMTOOL) test rules tests/promtool/*.test.yaml

promtool: promtool-check promtool-test

print-prometheus-image:
	@echo $(PROMETHEUS_IMAGE)

image:
	docker build -t $(IMAGE) .

image-test: image
	docker run --rm -v "$(CURDIR)/examples:/work/examples:ro" $(IMAGE) validate examples
	docker run --rm -v "$(CURDIR):/work:ro" $(IMAGE) generate examples --out generated --check
	docker run --rm $(IMAGE) budget --objective 99.9 --error-ratio 0.2% --elapsed 10d

demo:
	$(COMPOSE) up -d --wait

demo-test:
	$(PYTHON) deploy/compose/smoke_test.py

demo-down:
	$(COMPOSE) down -v

ci: lint test check-generated promtool
