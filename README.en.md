# LawVerify

English | [简体中文](README.md)

LawVerify helps lawyers parse case materials, review documents, and verify sources. This repository contains the Windows and macOS desktop app, the website, and the Node cloud platform.

[Website](https://lawverify.zhijing.fun/) · [Download](https://lawverify.zhijing.fun/download)

## Desktop workbench

`app/` uses React, SuperDoc, and Tauri. The local Go sidecar in `server/` delegates parsing and OCR to the Python Docling worker in `parser/`. The desktop app can retrieve evidence candidates from the current case. Account access and online legal-source lookup use the Node cloud API.

```powershell
npm --prefix app ci --ignore-scripts
.\dev-workbench.cmd
```

Open `http://127.0.0.1:1420` to try the simulated workbench. For the desktop build, offline models, and verification commands, see the [desktop guide](docs/desktop-dev-commands.md) and [Docling setup](parser/README.md).

The desktop app stores case data in `workspace-v1` under the current user's application data directory. [Workspace storage](docs/workspace-storage.md)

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

[Platform development](docs/platform-dev-commands.md) · [Deployment](deploy/README.md) · [Docker](docs/deployment-docker.md)
