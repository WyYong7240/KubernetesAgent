# Build at repository root; pin the base and resulting image by digest before deployment.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
WORKDIR /opt/pr10
COPY pyproject.toml ./
COPY app/ ./app/
RUN python -m pip install --no-cache-dir .
COPY server/ ./server/
COPY deploy/pr10-executor/20-scope.yaml deploy/pr10-executor/25-deployment-fields.yaml /opt/pr10/guards/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65534:65534
ENTRYPOINT ["python", "-m", "server.pr10_executor.service"]
