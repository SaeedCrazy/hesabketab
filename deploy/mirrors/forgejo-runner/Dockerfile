# حساب‌کتاب — ایمیج runner خودمیزبان «hk-linux» (همهٔ ابزار از میرورها و خزانهٔ ابزار با sha256؛ ۰۱ §۵-۱۵-۱، §۵-۱۶)
# ساخت روی شبکهٔ داخلی: docker build --build-arg TOOL_VAULT=https://vault.<ops>/tools --build-arg APT_SNAPSHOT=... .
# پایه همان ایمیج پین‌شدهٔ Python در deploy/versions.lock.toml (از Harbor پروژهٔ upstream).
ARG BASE_IMAGE=harbor.ops.example.ir/upstream/library/python:3.13.13-slim-trixie@sha256:aa938a849bcb82dce8f49480f056ab82bf5c1c3ebc294f0430f37b6820e7f286
FROM ${BASE_IMAGE}
ARG TOOL_VAULT
ARG APT_SNAPSHOT
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
# بسته‌های سیستم فقط از snapshot امضاشدهٔ aptly (deploy/mirrors/aptly/snapshot.sh)
COPY hk-apt.gpg /usr/share/keyrings/hk-apt.gpg
RUN echo "deb [signed-by=/usr/share/keyrings/hk-apt.gpg] ${APT_SNAPSHOT} trixie main" > /etc/apt/sources.list.d/hk.list \
 && rm -f /etc/apt/sources.list.d/debian.sources \
 && apt-get update && apt-get install -y --no-install-recommends \
      postgresql-client-18 pgbouncer valkey-server shellcheck git curl jq ca-certificates tar gzip xz-utils unzip openssl gnupg \
 && rm -rf /var/lib/apt/lists/*
COPY hk-internal-ca.pem /usr/local/share/ca-certificates/hk-internal-ca.crt
RUN update-ca-certificates
# node، uv، pnpm، gitleaks، actionlint، cosign، osv-scanner، squawk-cli و oasdiff: نسخه و sha256 فقط از deploy/versions.lock.toml
COPY tools/ci/install-tools.sh /opt/hk/install-tools.sh
COPY deploy/versions.lock.toml /opt/hk/deploy/versions.lock.toml
RUN mkdir -p /opt/hk/tools/ci && mv /opt/hk/install-tools.sh /opt/hk/tools/ci/ \
 && HK_TOOL_VAULT_URL="${TOOL_VAULT}" HK_CI_TOOLS_DIR=/opt/hk-ci-tools /opt/hk/tools/ci/install-tools.sh \
      node uv pnpm gitleaks actionlint cosign osv-scanner squawk-cli oasdiff
ENV HK_CI_TOOLS_DIR=/opt/hk-ci-tools PATH=/opt/hk-ci-tools/bin:$PATH UV_PYTHON_DOWNLOADS=never
