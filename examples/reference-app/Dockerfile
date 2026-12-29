FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JOINERY_DATA_DIR=/data

RUN groupadd --gid 10001 joinery && \
    useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin joinery && \
    mkdir -p /data /app && \
    chown -R joinery:joinery /data /app

WORKDIR /app
COPY requirements-web.lock /tmp/requirements-web.lock
COPY dist/elemental_joinery-*.whl /tmp/
RUN --mount=type=secret,id=build_ca if [ -f /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi; \
    pip install --no-cache-dir --no-deps -r /tmp/requirements-web.lock && \
    pip install --no-cache-dir --no-deps /tmp/elemental_joinery-*.whl && \
    pip check && python -c "import joinery.mcp, mcp; from importlib.metadata import version; assert version('mcp') == '2.3.0'" && \
    rm -f /tmp/requirements-web.lock /tmp/elemental_joinery-*.whl

COPY examples/reference-app/migrations /app/migrations
COPY examples/reference-app/static /app/static
COPY examples/reference-app/src/reference_app /app/reference_app
RUN chown -R joinery:joinery /app

USER 10001:10001
VOLUME ["/data"]
EXPOSE 8080

CMD ["uvicorn", "reference_app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-proxy-headers", "--no-access-log"]
