# حساب‌کتاب — ایمیج hk-backend (۰۱ D-08: یک ایمیج، چند نقش با `hk serve --role=…`).
# ساخت از ریشهٔ مخزن (context = ریشه، چون baseline فایل‌های docs/design/sql را در زمان اجرا می‌خواند؛ ADR 0003):
#   docker build -f backend/Dockerfile -t hk-backend:dev .
# پایه‌ها با digest پین‌اند و منبع اجرایی نسخه‌ها deploy/versions.lock.toml است. در CI بی‌اینترنت همین نام‌ها از
# Harbor داخلی (پروژهٔ upstream) و بسته‌های پایتون از devpi با hashهای uv.lock خوانده می‌شوند (۰۱ §۵-۱۵).
# هیچ فرمان BuildKit (`# syntax=`) و هیچ دانلود زمان بیلد بیرون از میرورها نیست.

ARG PYTHON_IMAGE=docker.io/library/python:3.13.13-slim-trixie@sha256:aa938a849bcb82dce8f49480f056ab82bf5c1c3ebc294f0430f37b6820e7f286
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.17@sha256:03bdc89bb9798628846e60c3a9ad19006c8c3c724ccd2985a33145c039a0577b

FROM ${UV_IMAGE} AS uv

# ---------- مرحلهٔ ۱: ساخت venv از uv.lock (فقط وابستگی‌های زمان اجرا، با hash) ----------
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.13 \
    UV_PROJECT_ENVIRONMENT=/opt/hesabketab/venv
WORKDIR /opt/hesabketab/backend
# لایهٔ وابستگی‌ها جدا از کد تا با تغییر کد دوباره دانلود نشوند
COPY backend/pyproject.toml backend/uv.lock backend/README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN uv sync --frozen --no-dev --no-editable
# زمان‌بندی‌ها، سال مالی و تاریخ‌ها به پایگاه منطقه‌های زمانی خود ایمیج پایه بندند؛ نبودش ساخت را می‌شکند، نه نخستین روز کار را
RUN /opt/hesabketab/venv/bin/python -c "from zoneinfo import ZoneInfo; ZoneInfo('Asia/Tehran')"

# ---------- مرحلهٔ ۲: زمان اجرا (بی uv، بی کامپایلر، کاربر غیر root) ----------
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="hk-backend" \
      org.opencontainers.image.description="Hesabketab backend (api, worker, scheduler, edge, migrate, platform-*)" \
      org.opencontainers.image.vendor="Hesabketab"
ENV PATH=/opt/hesabketab/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HK_BACKEND_ROOT=/opt/hesabketab/backend \
    HK_DESIGN_SQL_DIR=/opt/hesabketab/docs/design/sql \
    HK_CONFIG_FILE=/etc/hesabketab/hesabketab.toml
RUN groupadd --system --gid 10001 hk \
 && useradd --system --uid 10001 --gid hk --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin hk
COPY --from=build /opt/hesabketab/venv /opt/hesabketab/venv
# Alembic دو صفحه و فایل‌های SQL طراحی با همان چیدمان نسبی مخزن (backend/../docs/design/sql)
COPY backend/alembic.ini /opt/hesabketab/backend/alembic.ini
COPY backend/migrations /opt/hesabketab/backend/migrations
COPY backend/platform_migrations /opt/hesabketab/backend/platform_migrations
COPY docs/design/sql/*.sql /opt/hesabketab/docs/design/sql/
WORKDIR /opt/hesabketab/backend
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status != 200)"]
ENTRYPOINT ["hk"]
CMD ["serve", "--role", "api"]
