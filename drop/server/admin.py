"""Host-side admin commands, run inside the app container.

`python -m drop.server.admin enroll-code` mints a one-time enrolment code, the same one the web
app's "Add a machine" gives, for an owner who cannot sign in through a browser. It prints the code
alone on stdout. It does not migrate: the running server owns the schema.
"""

import argparse
import os
import sys
from pathlib import Path

from drop.common.timeutil import now_utc
from drop.server import db, enrollment
from drop.server.config import Settings
from drop.server.logs import configure_logging


def _enroll_code(data_dir: Path) -> int:
    path = data_dir / "drop.db"
    if not path.is_file():
        print(f"no database at {path}; is the server running with this DROP_DATA_DIR?",
              file=sys.stderr)
        return 2
    conn = db.connect(path)
    try:
        minted = enrollment.mint_code(conn, now_utc())
    finally:
        conn.close()
    print(minted.code)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m drop.server.admin")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("enroll-code", help="print a one-time code that enrols one machine")
    parser.parse_args(argv)
    settings = Settings.from_env(os.environ)
    configure_logging(os.environ)
    return _enroll_code(settings.data_dir)


if __name__ == "__main__":
    raise SystemExit(main())
