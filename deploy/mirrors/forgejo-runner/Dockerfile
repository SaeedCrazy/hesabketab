# حساب‌کتاب — ایمیج runner خودمیزبان «hk-linux» (همهٔ ابزار از میرورها و خزانهٔ ابزار با sha256؛ ۰۱ §۵-۱۵-۱، §۵-۱۶)
# ساخت روی شبکهٔ داخلی: docker build --build-arg TOOL_VAULT=https://vault.<ops>/tools --build-arg APT_SNAPSHOT=... .
# پایه همان ایمیج پین‌شدهٔ Python در deploy/versions.lock.toml (از Harbor پروژهٔ upstream).
ARG BASE_IMAGE=harbor.ops.example.ir/upstream/library/python:3.13.13-slim-trixie@sha256:aa938a849bcb82dce8f49480f056ab82bf5c1c3ebc294f0430f37b6820e7f286
FROM ${BASE_IMAGE}
ARG TOOL_VAULT
ARG APT_SNAPSHOT
ARG NODE_VERSION=24.16.0
ARG NODE_SHA256=TODO-pin
ARG UV_VERSION=0.11.17
ARG UV_SHA256=TODO-pin
ARG PNPM_VERSION=10.34.1
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
# بسته‌های سیستم فقط از snapshot امضاشدهٔ aptly (deploy/mirrors/aptly/snapshot.sh)
COPY hk-apt.gpg /usr/share/keyrings/hk-apt.gpg
RUN echo "deb [signed-by=/usr/share/keyrings/hk-apt.gpg] ${APT_SNAPSHOT} trixie main" > /etc/apt/sources.list.d/hk.list \
 && rm -f /etc/apt/sources.list.d/debian.sources \
 && apt-get update && apt-get install -y --no-install-recommends \
      postgresql-client-18 pgbouncer shellcheck git curl jq ca-certificates tar gzip unzip openssl \
 && rm -rf /var/lib/apt/lists/*
COPY hk-internal-ca.pem /usr/local/share/ca-certificates/hk-internal-ca.crt
RUN update-ca-certificates
RUN [[ "$NODE_SHA256" =~ ^[0-9a-f]{64}$ && "$UV_SHA256" =~ ^[0-9a-f]{64}$ ]] || { echo "pin NODE_SHA256/UV_SHA256 first"; exit 1; } \
 && curl -fsSL -o /tmp/node.tar.xz "${TOOL_VAULT}/node/${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
 && echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - \
 && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 && rm /tmp/node.tar.xz \
 && curl -fsSL -o /tmp/uv.tgz "${TOOL_VAULT}/uv/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" \
 && echo "${UV_SHA256}  /tmp/uv.tgz" | sha256sum -c - \
 && tar -xzf /tmp/uv.tgz -C /usr/local/bin --strip-components=1 && rm /tmp/uv.tgz \
 && npm install -g "pnpm@${PNPM_VERSION}"
# gitleaks، actionlint، cosign، osv-scanner با sha256 همان قفل
COPY tools/ci/install-tools.sh /opt/hk/install-tools.sh
COPY deploy/versions.lock.toml /opt/hk/deploy/versions.lock.toml
RUN mkdir -p /opt/hk/tools/ci && mv /opt/hk/install-tools.sh /opt/hk/tools/ci/ \
 && HK_TOOL_VAULT_URL="${TOOL_VAULT}" HK_CI_TOOLS_DIR=/opt/hk-ci-tools /opt/hk/tools/ci/install-tools.sh
ENV PATH=/opt/hk-ci-tools/bin:$PATH UV_PYTHON_DOWNLOADS=never
