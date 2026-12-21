FROM python:3.12-slim-bookworm AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential unixodbc-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./requirements.txt
RUN pip install --prefix=/install -r requirements.txt

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/usr/local/bin:/opt/mssql-tools18/bin:${PATH}"

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg mariadb-client unixodbc; \
    install -d /usr/share/postgresql-common/pgdg; \
    curl -fsSLo /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc; \
    printf '%s\n' \
      'Types: deb' \
      'URIs: https://apt.postgresql.org/pub/repos/apt' \
      'Suites: bookworm-pgdg' \
      "Architectures: $(dpkg --print-architecture)" \
      'Components: main' \
      'Signed-By: /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc' \
      > /etc/apt/sources.list.d/pgdg.sources; \
    curl -fsSLo /tmp/packages-microsoft-prod.deb https://packages.microsoft.com/config/debian/12/packages-microsoft-prod.deb; \
    dpkg -i /tmp/packages-microsoft-prod.deb; \
    rm -f /tmp/packages-microsoft-prod.deb; \
    apt-get update; \
    ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 postgresql-client-18; \
    apt-get purge -y --auto-remove curl gnupg; \
    rm -rf /var/lib/apt/lists/*

ARG BACKUP_UID=1000
ARG BACKUP_GID=1000
RUN if ! getent group "${BACKUP_GID}" >/dev/null; then groupadd --gid "${BACKUP_GID}" backupsvc; fi \
    && useradd --uid "${BACKUP_UID}" --gid "${BACKUP_GID}" --no-create-home --home-dir /app --shell /usr/sbin/nologin backupsvc \
    && mkdir -p /app /backups /var/lib/backup-manager \
    && chown "${BACKUP_UID}:${BACKUP_GID}" /backups /var/lib/backup-manager \
    && chmod 0700 /var/lib/backup-manager

WORKDIR /app
COPY --from=build /install/ /usr/local/
COPY app/ ./app/

USER ${BACKUP_UID}:${BACKUP_GID}
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
