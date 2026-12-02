# Prosper web app (React)

The new dashboard UI, built with React, TypeScript, Vite and Mantine. It talks
only to the backend's `/api/v1` routes ([contract](../docs/api-contract.md)).
Flask serves the production build at `/app`; the classic dashboard stays at `/`
until every screen has been rebuilt.

Rebuilt so far: **Dashboard** and **Positions**. P&L, Settings and Logs link to
the classic dashboard.

## Develop

Requires Node.js 20 or newer. Start the Python backend first
(`python dashboard.py` in the parent folder), then:

```powershell
npm ci
npm run dev
```

Open the URL Vite prints (`http://localhost:5173/app/`). Changes reload
instantly. The dev server forwards `/api` to `http://127.0.0.1:8050` (override
with the `PROSPER_BACKEND` environment variable) and removes the browser's
`Origin` header, so the backend's cross-site protection accepts the requests.

## Build

```powershell
npm run build
```

This writes `dist/`, which the backend serves at `http://127.0.0.1:8050/app/`.
Rebuild after every frontend change before deploying.

## Checks

```powershell
npm run typecheck
npm run lint
npm test
```

## API types

`src/api/schema.d.ts` is generated from `../docs/openapi.yaml`. After changing
the spec, run `npm run gen:api` and commit the result; type-checking then shows
every place in the UI affected by the change.

TypeScript is pinned to 5.9 because the type generator (`openapi-typescript`)
does not yet support TypeScript 7.
