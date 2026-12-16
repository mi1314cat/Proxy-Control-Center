"""Version and build metadata for the control center itself."""
from __future__ import annotations

import os

VERSION = "0.2.98"
CODENAME = "atlas-2"
PROTOCOL_VERSION = 2
RELEASE_PREFIX = "pcc-v"


def build_info() -> dict:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    commit = ""
    pin = ""
    try:
        with open(os.path.join(root, "BUILD_INFO"), "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("commit="):
                    commit = line.split("=", 1)[1].strip()
                elif line.startswith("pin="):
                    pin = line.split("=", 1)[1].strip()
    except OSError:
        pass
    release = f"{RELEASE_PREFIX}{VERSION}"
    return {"version": VERSION, "codename": CODENAME,
            "protocol_version": PROTOCOL_VERSION, "commit": commit,
            "release": release, "pin": pin or release}
