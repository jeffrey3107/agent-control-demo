import logging
from urllib.parse import urlsplit

import uvicorn

from app.config import load
from app.server import create_app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # httpx and the access log would print approval links and one-time codes.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load()
    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=urlsplit(settings.app_url).port or 8100, access_log=False
    )
