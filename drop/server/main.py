import os

import uvicorn

from drop.server.app_web import build_web_app
from drop.server.config import Settings


def main() -> None:
    app = build_web_app(Settings.from_env(os.environ))
    uvicorn.run(app, host="0.0.0.0", port=8760, workers=1)


if __name__ == "__main__":
    main()
