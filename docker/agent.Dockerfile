# Phase 4 agent image for Amazon Bedrock AgentCore Runtime (ARM64, HTTP on port 8080).
# Contains the generation pipeline and the requirements, NOT the answer key (labels.yaml):
# the deployed agent can never read the labels used to score it.
FROM python:3.12-slim

RUN useradd --uid 1000 --create-home agent
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -e .
COPY requirements/requirements.yaml ./requirements/requirements.yaml
COPY data/vss ./data/vss

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RRA_RUNS_ROOT=/tmp/runs

USER agent
EXPOSE 8080
ENTRYPOINT ["python", "-m", "rra.agent_app"]
