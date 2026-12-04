# Build from repository root. BASE_IMAGE must be an approved Python 3.12 image pinned by digest.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
RUN python -m pip install --no-cache-dir pydantic==2.12.3
WORKDIR /opt/pr8
COPY app/__init__.py /opt/pr8/app/__init__.py
COPY app/operations/__init__.py app/operations/registry.py app/operations/templates.py app/operations/resource_advice.py /opt/pr8/app/operations/
COPY app/policy/schemas.py /opt/pr8/app/policy/schemas.py
# The application policy __init__ imports control-plane services; the offline image must not.
RUN touch /opt/pr8/app/policy/__init__.py
COPY server/pr8_sandbox/offline.py /opt/pr8/offline.py
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/python", "-I", "/opt/pr8/offline.py"]
