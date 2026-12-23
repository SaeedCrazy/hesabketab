# زنجیرهٔ تأمین آفلاین: میرورها، ایستگاه واردات و build بی‌اینترنت

> **مخاطب:** مسئول زیرساخت و CI. **وضعیت:** فاز ۰ (قالب‌ها و اسکریپت‌ها آماده؛ سرورها منتظر صاحب محصول؛ نقشهٔ راه فاز ۰
> «از صاحب محصول»). **مرجع:** [۰۱ §۵-۱۵](../design/01-architecture.md) و D-12؛ تصمیم‌ها:
> [ADR 0008](../adr/0008-ci-and-supply-chain.md) و [ADR 0009](../adr/0009-signing-openbao.md)؛ قالب‌ها:
> [`deploy/mirrors/`](../../deploy/mirrors/README.md).

## ۱. اصل

اعتماد به **قفل**، نه به میرور: هر بسته با hash ثبت‌شده در `uv.lock` (`--require-hashes`)، `pnpm-lock.yaml`
(`integrity`)، `Cargo.lock`، `verification-metadata.xml` یا `deploy/versions.lock.toml` (sha256 ابزار، digest ایمیج)
سنجیده می‌شود. پس میرور داخلی یا میرور ایرانی می‌تواند منبع ایستگاه واردات باشد بی اینکه به آن اعتماد کنیم.

## ۲. اجزا

| اکوسیستم | میرور داخلی | قالب | نشانی مصرف (متغیر) | راستی‌آزمایی |
|---|---|---|---|---|
| ایمیج OCI | Harbor 2.15.1، پروژه‌های `upstream` (فقط‌خواندنی) و `hk` (فقط امضاشده) | `harbor/` | `HK_HARBOR`؛ containerd: `client/containerd-registries.yaml` | digest قفل؛ cosign (ADR 0009)؛ Trivy آفلاین |
| PyPI | devpi 6.20.1 با `--offline-mode`؛ ایندکس `hk/prod` | `devpi/` | `UV_DEFAULT_INDEX` (نام قدیمی `UV_INDEX_URL`) و `HK_UV_MIRROR=1` | hash `uv.lock` |
| npm | Verdaccio 6.7.2 بی uplink | `verdaccio/` | `npm_config_registry`، `COREPACK_NPM_REGISTRY` | `integrity` قفل pnpm |
| crates و rustup | panamax | `panamax/` | `client/cargo-config.toml`، `RUSTUP_DIST_SERVER` | `Cargo.lock`؛ امضای toolchain |
| Maven، Google، Gradle | Reposilite 3 | `reposilite/` | `client/gradle-init.gradle` | `verification-metadata.xml` |
| Debian و PGDG | aptly (snapshot تاریخ‌دار، امضای داخلی) | `aptly/` | `deb [signed-by=…] …/hk/<date> trixie main` | GPG |
| ابزار و toolchain | خزانهٔ ابزار (`<tool>/<version>/<asset>`) | `import/tools.sh` | `HK_TOOL_VAULT_URL`، `PLAYWRIGHT_DOWNLOAD_HOST`، `UV_PYTHON_INSTALL_MIRROR` | sha256 در `versions.lock.toml` |
| پایگاه آسیب‌پذیری | نسخهٔ روزانهٔ OSV و trivy-db | — | `HK_OSV_DB_DIR`؛ Harbor `trivy.offline_scan` | تاریخ تازگی |

قرارداد کامل متغیرها: [`deploy/mirrors/client/mirrors.env.example`](../../deploy/mirrors/client/mirrors.env.example).

## ۳. نصب میرورها (یک‌بار؛ روی سرورهای صاحب محصول)

1. **CA داخلی و TLS:** گواهی هر میرور از CA داخلی (۰۱ §۵-۱۹؛ ADR 0009)؛ همه پشت Caddy.
2. **Harbor:** نصب‌کنندهٔ آفلاین از خزانه، `harbor.yml` از `harbor/harbor.yml.tmpl` با `envsubst`، `./install.sh
   --with-trivy`، سپس `harbor/bootstrap.sh` (پروژه‌ها و tag تغییرناپذیر)؛ robotها در OpenBao (`kv/ci/harbor/<robot>`).
3. **devpi:** `devpi/devpi-server.service` (کاربر `devpi`، `--offline-mode`)، سپس `devpi/devpi-init.sh`.
4. **Verdaccio:** `verdaccio/config.yaml` (بی uplink؛ ثبت‌نام بسته؛ فقط `import-station` منتشر می‌کند).
5. **panamax، Reposilite، aptly:** فایل‌های همان پوشه‌ها؛ aptly با کلید امضای داخلی.
6. **شبکه:** runnerهای CI و خوشه فقط به این میرورها و Forgejo خروجی دارند (NetworkPolicy و فایروال؛ ۰۱ §۵-۱۵-۱).

## ۴. ایستگاه واردات (هر بار که قفل یا versions.lock.toml عوض می‌شود)

ایستگاه: VM سخت‌شده در شبکهٔ جدا که فقط خروجی دارد (یا از میرور ایرانی تغذیه می‌شود). همهٔ اسکریپت‌ها گزارش JSONL
(`report.jsonl`: نوع، نام، نسخه، منبع، sha256، اندازه) می‌سازند و با `COSIGN_KEY` (کلید Transit `hashivault://hk-import`؛
ADR 0009) امضا می‌کنند. بی `COSIGN_KEY` اجرا «خشک» است و گزارش بی امضا می‌ماند.

```bash
export IMPORT_OUT=/srv/import/$(date -u +%Y%m%d)
deploy/mirrors/import/pypi.sh --upload     # wheelhouse از هر uv.lock با --require-hashes + uv_build؛ upload به devpi hk/staging
deploy/mirrors/import/npm.sh               # Verdaccio موقت با uplink، نصب frozen، بستهٔ storage
HARBOR=harbor.<ops> deploy/mirrors/import/images.sh   # crane copy با همان digest به upstream/…
deploy/mirrors/import/tools.sh             # خزانهٔ ابزار با sha256 قفل؛ «TODO-pin» وارد نمی‌شود
```

سپس: دروازهٔ مجوز و آسیب‌پذیری روی همین نسخه‌ها (`tools/ci/run-local.sh license vuln-scan`)، `devpi push` از
`hk/staging` به `hk/prod`، انتقال storage به Verdaccio داخلی، و بایگانی `IMPORT_OUT` با گزارش امضاشده در خزانهٔ انتشار
(۱۰ سال؛ ۰۱ §۵-۱۵-۱).

**آزموده‌شده این‌جا:** `pypi.sh` (۸۴ wheel برای backend و `deploy/ci` به‌اضافهٔ `uv_build`، گزارش ۸۴ ردیفی) و `tools.sh`
(هفت ابزار با sha256، از جمله uv، pnpm و Node؛ ۹ ابزار هنوز «TODO-pin»)؛ `install-tools.sh` از همان خزانه با `file://` نصب کرد و
فایل دست‌کاری‌شده را رد کرد. `npm.sh` و `images.sh` به Verdaccio و Harbor نیاز دارند و فقط از نظر نحو (shellcheck) سنجیده شدند.

## ۵. Forgejo و runner

- **Forgejo** (`app.ini`): `[actions] ENABLED = true`، `DEFAULT_ACTIONS_URL = self`؛ مخزن‌های `actions/checkout`،
  `actions/upload-artifact` در سازمان `actions` همان Forgejo mirror می‌شوند (همان SHA پین‌شده در workflowها).
- **runner:** `deploy/mirrors/forgejo-runner/config.yml` (برچسب `hk-linux`، volumeهای cache uv و store pnpm و پایگاه
  OSV) و ایمیج `forgejo-runner/Dockerfile` (پایهٔ Python پین‌شده، بسته‌ها از snapshot aptly، Node، uv، pnpm و
  ابزار CI همه با `install-tools.sh` از خزانه و با sha256 همان قفل). digest ایمیج پس از امضا در `config.yml` و
  `versions.lock.toml` ثبت می‌شود.
- **متغیرهای سازمان:** `HK_HARBOR`، `HK_DEVPI_URL`، `HK_VERDACCIO_URL`، `HK_TOOL_VAULT`، `HK_OSV_DB_DIR`.

## ۶. build کاملاً آفلاین چطور کار می‌کند

سه لایه، هرکدام بی لایهٔ بالاتر کار می‌کند:

1. **میرور (بی اینترنت):** Python با `HK_UV_MIRROR=1`: `uv export --frozen --format requirements-txt` و
   `uv pip sync --require-hashes` از devpi، چون `uv sync --frozen` نشانی‌های `files.pythonhosted.org` درون قفل را
   می‌خواهد (ADR 0008 §۳). سازگاری قفل با `uv lock --check --offline`. npm با `npm_config_registry`؛ ابزار با
   `HK_TOOL_VAULT_URL`؛ ایمیج با Harbor و digest.
2. **cache گرم (بی هیچ شبکه):** پس از یک نصب، `uv sync --frozen --offline` (یا در حالت میرور `uv pip sync` با
   `UV_OFFLINE=1`) و `pnpm install --frozen-lockfile --offline` از cache uv و store pnpm روی volume runner.
3. **خزانهٔ انتشار:** برای هر نسخه wheelhouse، store pnpm، storage Verdaccio، ایمیج‌ها و SBOM بایگانی می‌شوند تا build
   همان نسخه سال‌ها بعد بی هیچ میرور زنده تکرار شود.

**اثبات‌های این محیط (2026-11-28):**

| آزمون | شرایط | نتیجه |
|---|---|---|
| `uv sync --frozen --offline` (backend و `deploy/ci`) در venv تازه | پروکسی HTTP و HTTPS مرده، پس از یک نصب آنلاین | ۵۳ و ۴۵ بسته از cache؛ ۹۶ آزمون واحد سبز |
| `pnpm install --frozen-lockfile --offline` در کپی تازهٔ `frontend/` بی `node_modules` | registry و پروکسی مرده | ۴۳۸ بسته از store در ~۵ ثانیه؛ build وب و ۵۷ آزمون `@hk/money` سبز |
| حالت میرور: ایندکس PEP 503 ایستا (wheelhouse همین ایستگاه) به‌جای devpi | cache خالی uv، اینترنت مرده | `lock-check`، `lint-py`، `type-py`، `arch-py`، `ci-self` سبز؛ سپس `offline-build` با `UV_OFFLINE=1` سبز |
| `uv sync --frozen` با `UV_DEFAULT_INDEX` میرور | همان | **ناموفق** (نشانی PyPI درون قفل) ← دلیل حالت `HK_UV_MIRROR` |

job `offline-build` در `tools/ci/run-local.sh` لایهٔ ۲ را در هر اجرا (و در nightly روی Forgejo پس از نصب از میرور) تکرار
می‌کند.

## ۷. عیب‌یابی

| نشانه | علت و راه |
|---|---|
| uv: `Failed to download … files.pythonhosted.org` روی runner | `HK_UV_MIRROR=1` تنظیم نشده |
| uv: `has no publish time` | `uv lock` (نه `--check --offline`) روی ایندکسی بی `upload-time`؛ قفل را روی ایستگاه با PyPI بسازید |
| `Network connectivity is disabled … not found in the cache` | cache از همین میرور گرم نشده (اول `lock-check`) |
| pnpm: `ERR_PNPM_NO_OFFLINE_TARBALL` | store volume خالی است یا tarball در Verdaccio نیست (`import/npm.sh` دوباره) |
| `install-tools: … sha256 mismatch` | فایل خزانه با قفل نمی‌خواند؛ هرگز sha256 قفل را برای رفع آن عوض نکنید، واردات را تکرار کنید |
| Harbor: `pull … denied` در پروژهٔ `hk` | ایمیج امضای cosign ندارد (`enable_content_trust_cosign`) |

## ۸. باقی‌مانده برای صاحب محصول

سرور یا ارائه‌دهندهٔ ابری برای CI و میرورها (پرسش ۱۱ پژوهش، R-06)، دامنهٔ عملیات (`OPS_DOMAIN`)، و نصب گام‌های §۳ و §۵.
تا آن زمان CI روی GitHub با همان `run-local.sh` اجرا می‌شود.
