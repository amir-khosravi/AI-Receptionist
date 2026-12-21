"""Run the simulated booking on this computer: ``uv run demo/run.py``, then open http://localhost:8788."""

from __future__ import annotations

import uvicorn

from local_demo.app import SITE, create

if __name__ == "__main__":
    if not SITE.is_dir():
        print("The website is not built yet: run `npm ci` and `npm run build` in web/site first.")
    print("Simulated booking on http://localhost:8788 (nothing is sent or booked for real)")
    uvicorn.run(create(), host="127.0.0.1", port=8788, log_level="warning")
