"""Production Uvicorn entry point with early worker shutdown."""
import asyncio
from types import FrameType

import uvicorn

from app.main import app


class DavarnaServer(uvicorn.Server):
    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        shutdown = getattr(app.state, "worker_shutdown", None)
        if shutdown is not None:
            # Wake workers before Uvicorn drains HTTP connections and invokes
            # lifespan shutdown. Schedule safely from the signal handler.
            asyncio.get_running_loop().call_soon_threadsafe(shutdown.request)


if __name__ == "__main__":
    DavarnaServer(uvicorn.Config(app, host="0.0.0.0", port=8000)).run()
