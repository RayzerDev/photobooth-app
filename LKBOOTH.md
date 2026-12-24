# LK Booth fork notes

Fork of photobooth-app installed on LK Booth booths (pinned by commit in lk_booth
`src/config/photobooth-app-version.json`; booths update themselves to that commit).

## LK-specific changes
- `uisettings.lkbooth_guest_ui` (default false): turns on the LK guest UI of the bundled frontend.
- `src/web/frontend/`: bundle built from RayzerDev/photobooth-frontend (see its `LKBOOTH.md`).
- `pyproject.toml`: `opentelemetry-api<1.46` (1.46 breaks fastapi telemetry: HTTP 500 everywhere).
- gphoto2 backend: waits up to 120 s for the USB camera at startup; default `iso` 400 instead of Auto.
- Failed captures: reported to the job at once (`StillRequest.fail`), and the pose is counted down again once instead of
  losing the session (`wait_for_still_file_or_retry`). A reopened gphoto2 camera gets its settings again (`reinitialize`).
- Share: one request at a time, 20 s limit, and a timeout stops the whole print process group (`utils/run_command.py`).
- Deleting an item whose original file is gone deletes the rest instead of stopping halfway. Media files are counted once a
  minute, not every 2 s.
- `PATCH /api/filter/{id}` also takes a collage (upstream: single images only): it is assembled again from its poses with the
  filter, the frame keeps its colors and the poses stay as taken. lk_booth's agent sends the rewritten file to the online gallery.
- A connecting SSE client is told when the booth is idle (backport of upstream 287c8c68).

## Before pinning a new commit
Install it fresh with pip (no uv.lock, like pipx on the booths), check `/api/config` returns 200, and
run lk_booth's `npm run test:booth-app` contract test against it.
