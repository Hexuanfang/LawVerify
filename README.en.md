# LawVerify

English | [简体中文](README.md)

LawVerify helps lawyers parse case materials, review documents, and verify sources. This repository contains the Windows and macOS desktop app, the website, and the Node cloud platform.

[Website](https://lawverify.zhijing.fun/) · [Download](https://lawverify.zhijing.fun/download)

## Repository layout

| Directory | Contents |
| --- | --- |
| [app/](app/) | Python desktop backend, parsing, review, retrieval, and workbench frontend |
| [app/src-tauri/](app/src-tauri/) | Native Tauri host, Windows file picker, and Python backend bridge |
| [cloud-server/](cloud-server/) | Node cloud API and PostgreSQL migrations |
| [web/](web/) | Website, account center, and admin console |
| [deploy/](deploy/) | Deployment configuration, desktop launcher, signing material, and release archives |
| [scripts/](scripts/) | Development, build, and platform operations scripts |
| [tests/](tests/) | Integration tests and desktop acceptance tests |
| [docs/](docs/README.md) | Architecture, interfaces, and developer guides |

Desktop development uses the Python backend, parsing, retrieval, review and offline models in `app/`. Releases retain the bundled `local-evidence-cpu` runtime directory. Desktop scripts are under [scripts/desktop/](scripts/desktop/).

## Native Tauri project

Tauri launches the Python desktop backend over local JSON Lines. The backend owns case storage, PDF preview, document parsing, retrieval, and Harness review. Account access and online legal-source lookup use the Node cloud API. The native project currently has no workbench interface.

```powershell
cargo test --locked --manifest-path app/src-tauri/Cargo.toml
.\dev-workbench.cmd
```

For native desktop builds, backend configuration, and verification commands, see the [desktop guide](docs/development/desktop-dev-commands.md).

The desktop app stores case data in `workspace-v1` under the current user's application data directory. [Workspace storage](docs/development/workspace-storage.md)

## Website and cloud platform

`web/` serves the website, account center, and administration pages. `cloud-server/` provides accounts, billing, payment, invoicing, downloads, and gateway APIs backed by PostgreSQL.

```powershell
npm --prefix cloud-server ci
npm --prefix web ci
```

Create each module's `.env.local` from its `.env.example` when setting up a new local environment. Set the cloud PostgreSQL `DATABASE_URL`, a unique `JWT_SECRET`, website origins, and callback URLs. To use the isolated PostgreSQL service from this repository, run `docker compose -f docker-compose.cloud-postgres.yml up -d`.

```powershell
npm --prefix cloud-server run migrate
.\platform-dev.cmd start -Rebuild
.\platform-dev.cmd status
```

The script manages ports `4273` and `8788`. Check which processes own those ports before running it, since it stops their current owners. Run `platform-dev.cmd stop` to stop the local services. Set `LAWVERIFY_ACCOUNT_URL=http://127.0.0.1:8788` to connect the desktop app to the local account service.

[Platform development](docs/development/platform-dev-commands.md) · [Deployment](deploy/README.md) · [Docker](docs/deployment/deployment-docker.md)
