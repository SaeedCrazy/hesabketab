# حساب‌کتاب — ایمیج PgBouncer توسعه و CI (۰۱ §۵-۱۶ job db-py[pgbouncer]؛ ADR 0001)
# پایه همان ایمیج PostgreSQL پین‌شده است که مخزن apt.postgresql.org را از پیش دارد؛ پس هیچ مخزن یا کلید تازه‌ای
# لازم نیست و میرور aptly همان منبع را آینه می‌کند. نسخه و digest: deploy/versions.lock.toml.
FROM docker.io/library/postgres:18.7-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328

ARG PGBOUNCER_VERSION=1.26.1
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends "pgbouncer=${PGBOUNCER_VERSION}-*"; \
    apt-get clean; rm -rf /var/lib/apt/lists/*; \
    pgbouncer --version | grep -q "PgBouncer ${PGBOUNCER_VERSION}"

USER postgres
EXPOSE 6432
ENTRYPOINT ["pgbouncer"]
CMD ["/etc/pgbouncer/pgbouncer.ini"]
