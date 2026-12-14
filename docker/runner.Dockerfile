# Image that runs GENERATED tests. It contains only what the tests may use:
# pytest, the KUKSA client, our wrapper (rra.kuksa_api) and the fault layer (rra.faults).
# No model SDKs, no AWS SDK.
FROM python:3.12-slim

RUN pip install --no-cache-dir "kuksa-client==0.6.0" "pytest==9.2.0" \
 && useradd --uid 1000 --create-home tester

WORKDIR /work
COPY src/rra/__init__.py src/rra/kuksa_api.py src/rra/faults.py /app/rra/
COPY docker/runner_conftest.py /work/conftest.py

ENV PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER tester
ENTRYPOINT ["python", "-m", "pytest", "-p", "no:cacheprovider", "-q"]
