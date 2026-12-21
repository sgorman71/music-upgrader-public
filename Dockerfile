# Single coordinator image built by Docker.
FROM python:3.15.3-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PATH=/opt/venv/bin:$PATH

# Freeze both ordinary and security package resolution. Keep signature verification.
RUN rm -f /etc/apt/sources.list /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list \
    && printf '%s\n' \
       'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261220T000000Z/ trixie main' \
       'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20261220T000000Z/ trixie-security main' \
       > /etc/apt/sources.list.d/snapshot.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg=7:7.1.6-0+deb13u1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.lock /app/requirements.lock
RUN python -m venv /opt/venv \
    && /opt/venv/bin/python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.lock \
    && /opt/venv/bin/python -m pip check
COPY src/ /app/src/
COPY migrations/ /app/migrations/
ARG APP_UID=10001
ARG APP_GID=10001
RUN mkdir -p /state \
    && chown ${APP_UID}:${APP_GID} /state \
    && chmod 700 /state \
    && chmod -R a-w /app
LABEL org.opencontainers.image.source="https://github.com/sgorman71/music-upgrader-public" \
      org.opencontainers.image.description="Music download verification and explicitly approved Lidarr imports"
USER ${APP_UID}:${APP_GID}
EXPOSE 8787
ENTRYPOINT ["python", "-m", "music_upgrader"]
CMD ["--database", "/state/workflow.sqlite", "--admin-password-hash-file", "/run/secrets/admin-password-hash", "--cli-token-file", "/run/secrets/cli-token", "--session-secret-file", "/run/secrets/session-secret", "--host", "0.0.0.0", "--port", "8787"]
