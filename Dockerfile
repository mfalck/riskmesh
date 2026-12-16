# RiskMesh API server
#   docker build -t riskmesh .
#   docker run -p 127.0.0.1:8000:8000 -e RISKMESH_AUTH_MODE=local -e RISKMESH_BACKEND=sql -e RISKMESH_SQL_URL=... riskmesh
# Login is off unless RISKMESH_AUTH_MODE (or riskmesh.toml) turns it on - and without login (or an API key)
# the server refuses to start here, since it listens on 0.0.0.0. If a proxy in front does the login,
# set RISKMESH_ALLOW_OPEN=1.
# See docker-compose.yml for a complete setup with PostgreSQL and backups.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    RISKMESH_CONFIG=/config/riskmesh.toml

# Debian's security fixes the base image does not have yet: shadow (passwd, login.defs) for CVE-2026-150246.
# Remove when python:3.15-slim is rebuilt with them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade passwd login.defs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE requirements.lock ./
COPY riskmesh ./riskmesh
# exactly the packages in requirements.lock (made by tools/lock.py), checked against their checksums
RUN pip install --require-hashes -r requirements.lock \
    && pip install --no-deps --no-build-isolation . \
    && pip check \
    && useradd --system --uid 1000 --home /data riskmesh \
    && mkdir -p /data /config && chown riskmesh /data

USER riskmesh
WORKDIR /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

CMD ["riskmesh", "serve", "--host", "0.0.0.0", "--port", "8000"]
