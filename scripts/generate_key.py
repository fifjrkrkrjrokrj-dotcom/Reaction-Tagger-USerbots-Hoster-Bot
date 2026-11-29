#!/usr/bin/env python3
"""Generate a strong SESSION_ENCRYPTION_KEY.

Run once, then store the output in Railway/VPS environment variables and in a
password manager.  Changing this key later makes existing encrypted sessions
undecryptable; accounts must then be removed and added again.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.crypto import generate_key, parse_key_fingerprint  # noqa: E402


def main() -> None:
    key = generate_key()
    print("SESSION_ENCRYPTION_KEY=" + key)
    print("# fingerprint:", parse_key_fingerprint(key))
    print("# Store this key separately from database backups.")


if __name__ == "__main__":
    main()
