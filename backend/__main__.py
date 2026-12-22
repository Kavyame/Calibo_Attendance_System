"""Local launcher. Prompted credentials are only used by this process."""

import uvicorn

from .database import prompt_db_credentials
from .main import app


if __name__ == "__main__":
    prompt_db_credentials()
    uvicorn.run(app, host="127.0.0.1", port=8000)
