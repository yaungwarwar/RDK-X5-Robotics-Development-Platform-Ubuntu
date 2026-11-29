#!/usr/bin/env python3
"""Set the RDK Control Center operator password (run on the target, as the service user).

Writes an scrypt hash to <state_dir>/auth.json with mode 0600. The password is
read from the terminal and is never echoed, logged or passed on the command line.
Restart the backend afterwards so existing sessions end.
"""

import argparse
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.adapters.auth import PASSWORD_FILE, hash_password  # noqa: E402
from app.adapters.state import StateDir  # noqa: E402
from app.config.settings import load_settings  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", help="settings file (default: $RDK_CONFIG)")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error("run as the service user, not root")
    settings = load_settings(args.config)
    first = getpass.getpass("New operator password: ")
    if first != getpass.getpass("Repeat password: "):
        parser.error("passwords do not match")
    try:
        record = hash_password(first)
    except ValueError as error:
        parser.error(str(error))
    state = StateDir(settings.resolved_state_dir())
    target = state.write_json(PASSWORD_FILE, record)
    print(f"Password hash written to {target} (mode 0600). Restart the backend.")
    if not settings.auth.enabled:
        print('Note: login is off until "auth": {"enabled": true} is set in the config.')


if __name__ == "__main__":
    main()
