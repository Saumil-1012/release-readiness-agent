# Phase 4 test worker: runs ONE requirement's generated tests on a fresh KUKSA broker process.
# Used by ECS Fargate (ARM64) in the cloud and by `make worker-check` locally.
# It contains the official databroker binary and VSS file, copied from the pinned image,
# plus pytest, the KUKSA client, our wrapper and the fault layer. No model SDK, no AWS SDK.
FROM ghcr.io/eclipse-kuksa/kuksa-databroker:0.7.2@sha256:27a134f15e3caf79156c72434123babb26e9b80bd5423434c85061d074f74658 AS broker

FROM python:3.12-slim
RUN pip install --no-cache-dir "kuksa-client==0.6.0" "pytest==9.2.0" \
 && useradd --uid 1000 --create-home tester \
 && mkdir /scratch && chown tester:tester /scratch

COPY --from=broker /app/databroker /app/databroker
COPY --from=broker /vss_release_6.0.json /app/vss_release_6.0.json
COPY src/rra/__init__.py src/rra/kuksa_api.py src/rra/faults.py src/rra/runner.py src/rra/worker.py /app/rra/
COPY docker/runner_conftest.py /app/conftest.py

# The root filesystem is read-only in ECS; /scratch is the only writable place.
# ECS copies a VOLUME's owner into the task's empty volume, so uid 1000 can write to it.
VOLUME ["/scratch"]
ENV TMPDIR=/scratch \
    PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER tester
WORKDIR /scratch
ENTRYPOINT ["python", "-m", "rra.worker"]
