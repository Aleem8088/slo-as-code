# Build stage: install the package and its two dependencies into a venv.
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
RUN python -m venv /opt/venv
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN /opt/venv/bin/pip install . && /opt/venv/bin/pip uninstall -y pip

# Runtime stage: same base, no build tooling, non-root.
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
LABEL org.opencontainers.image.title="slo-as-code" \
      org.opencontainers.image.description="SLO specs to Prometheus rules, burn-rate alerts and Grafana dashboards" \
      org.opencontainers.image.source="https://github.com/Aleem8088/slo-as-code" \
      org.opencontainers.image.licenses="MIT"
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /opt/venv /opt/venv
USER 65532:65532
WORKDIR /work
# A one-shot CLI, not a service, so there is nothing for a HEALTHCHECK to probe.
HEALTHCHECK NONE
ENTRYPOINT ["slo-as-code"]
CMD ["--help"]
