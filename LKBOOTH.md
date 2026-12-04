# LK Booth fork notes

Fork of photobooth-app installed on LK Booth booths (pinned by commit in lk_booth
`src/config/photobooth-app-version.json`; booths update themselves to that commit).

## LK-specific changes
- `uisettings.lkbooth_guest_ui` (default false): turns on the LK guest UI of the bundled frontend.
- `src/web/frontend/`: bundle built from RayzerDev/photobooth-frontend (see its `LKBOOTH.md`).
- `pyproject.toml`: `opentelemetry-api<1.46` (1.46 breaks fastapi telemetry: HTTP 500 everywhere).
- gphoto2 backend: waits up to 120 s for the USB camera at startup; default `iso` 400 instead of Auto.

## Before pinning a new commit
Install it fresh with pip (no uv.lock, like pipx on the booths), check `/api/config` returns 200, and
run lk_booth's `npm run test:booth-app` contract test against it.
