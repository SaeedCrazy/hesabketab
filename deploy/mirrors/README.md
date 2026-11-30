# میرورهای داخلی و ایستگاه واردات

قالب‌های پیکربندی زنجیرهٔ تأمین آفلاین (۰۱ §۵-۱۵). راهنمای کامل نصب، جریان واردات و build آفلاین:
[docs/runbooks/supply-chain-mirrors.md](../../docs/runbooks/supply-chain-mirrors.md)؛ تصمیم‌ها:
[ADR 0008](../../docs/adr/0008-ci-and-supply-chain.md).

| پوشه | محتوا |
|---|---|
| `client/` | قرارداد متغیرهای محیطی (`mirrors.env.example`)، `cargo-config.toml`، `gradle-init.gradle`، `containerd-registries.yaml` |
| `harbor/` | `harbor.yml.tmpl`، پروژه‌های `upstream` و `hk` (`projects.json`) و `bootstrap.sh` |
| `devpi/` | واحد systemd با `--offline-mode` و `devpi-init.sh` (ایندکس‌های `hk/staging` و `hk/prod`) |
| `verdaccio/` | `config.yaml` داخلی بی uplink و `config.import.yaml` ایستگاه |
| `panamax/` | `mirror.toml` (rustup و crates) |
| `reposilite/` | پیکربندی مشترک Reposilite 3 (Maven Central، Google، Gradle Plugin Portal) |
| `aptly/` | `aptly.conf` و `snapshot.sh` (snapshot تاریخ‌دار Debian 13 و PGDG) |
| `import/` | اسکریپت‌های ایستگاه: `pypi.sh`، `npm.sh`، `images.sh`، `tools.sh` و `lib.sh` (گزارش JSONL امضاشده با cosign) |
| `forgejo-runner/` | `config.yml` و `Dockerfile` ایمیج runner «hk-linux» |
