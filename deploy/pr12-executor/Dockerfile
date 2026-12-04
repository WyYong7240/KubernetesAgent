ARG BASE_IMAGE
FROM ${BASE_IMAGE}
WORKDIR /opt/pr10
COPY pyproject.toml ./
COPY app/ ./app/
RUN chmod -R a+rX /opt/pr10/app
RUN python -m pip install --no-cache-dir .
COPY server/ ./server/
COPY deploy/pr12-executor/20-scope.yaml deploy/pr12-executor/25-deployment-fields.yaml /opt/pr10/guards/
COPY deploy/pr11-metrics/health-policy.json /etc/pr11/health-policy.json
COPY deploy/pr11-metrics/ca.crt /etc/pr11/metrics-ca.crt
RUN chmod -R a+rX /opt/pr10/server /opt/pr10/guards /etc/pr11
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 VERIFICATION_POLICY_FILE=/etc/pr11/health-policy.json
USER 65534:65534
RUN python -c "from app.security.database import validate_runtime_database; from app.verification.collector import HealthCollector; from app.verification.config import ServiceHealth; import server.pr10_executor.service; import ssl; ssl.create_default_context(cafile='/etc/pr11/metrics-ca.crt')"
ENTRYPOINT ["python", "-m", "server.pr10_executor.service"]
