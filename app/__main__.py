import logging
import os
from urllib.parse import urlsplit

import uvicorn

from app.config import load
from app.server import create_app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # httpx and the access log would print approval links and one-time codes.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load()
    # Only this computer can reach it, unless a container sets HOST.
    host = os.environ.get("HOST") or "127.0.0.1"
    uvicorn.run(
        create_app(settings), host=host, port=urlsplit(settings.app_url).port or 8100, access_log=False
    )
