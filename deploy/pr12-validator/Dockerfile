# Build from repository root; pass the approved Python 3.12 base digest explicitly.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
RUN python -m pip install --no-cache-dir pydantic==2.12.3 python-dotenv==1.2.1 PyYAML==6.0.3
WORKDIR /opt/pr8
COPY app/__init__.py /opt/pr8/app/__init__.py
COPY app/operations/__init__.py app/operations/registry.py app/operations/policy.py app/operations/templates.py app/operations/resource_advice.py app/operations/constraints.py /opt/pr8/app/operations/
COPY app/policy/schemas.py /opt/pr8/app/policy/schemas.py
COPY app/context/config.py /opt/pr8/app/context/config.py
COPY app/core/config.py /opt/pr8/app/core/config.py
COPY app/validation/contracts.py /opt/pr8/app/validation/contracts.py
# Deliberately omit control-plane package initializers, database and web application.
RUN touch app/policy/__init__.py app/context/__init__.py app/core/__init__.py app/validation/__init__.py
COPY server/__init__.py /opt/pr8/server/__init__.py
COPY server/pr8_validator/ /opt/pr8/server/pr8_validator/
COPY deploy/pr12-validator/20-dry-run-scope.yaml deploy/pr12-validator/25-deployment-fields.yaml /opt/pr8/guards/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/python", "-m", "server.pr8_validator.service"]
