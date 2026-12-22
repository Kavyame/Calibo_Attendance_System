"""Local launcher. Prompted credentials are only used by this process."""

import os
from getpass import getpass

import uvicorn

from .main import app


if __name__ == "__main__":
    if not os.getenv("DB_USER"):
        os.environ["DB_USER"] = input("MySQL username: ").strip()
    if not os.getenv("DB_PASSWORD"):
        os.environ["DB_PASSWORD"] = getpass("MySQL password: ")
    uvicorn.run(app, host="127.0.0.1", port=8000)
