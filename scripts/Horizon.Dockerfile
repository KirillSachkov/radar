FROM python:3.12.12-slim
RUN pip install --no-cache-dir uv==0.13.8
ARG SHA
WORKDIR /work/${SHA}
RUN chown 10001:10001 .
USER 10001:10001
ENV HOME=/tmp RADAR_HORIZON_ROOT=/work PYTHONDONTWRITEBYTECODE=1
COPY --chown=10001:10001 upstream/ .
RUN uv sync --locked --extra dev --no-editable --no-cache
COPY --chown=10001:10001 manifest.json .venv/radar-build.json
COPY --chown=10001:10001 offline /offline
RUN test -r .venv/radar-build.json && test -r /offline/radar/__init__.py
