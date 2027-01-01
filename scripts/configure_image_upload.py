"""Hash the admin password from stdin, never argv or logs."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile

def main():
    password = sys.stdin.buffer.read(801)
    if not 12 <= len(password) <= 200:
        raise SystemExit("Image admin password must be 12–200 bytes")
    destination = Path(".image_upload_auth.json")
    try:
        current = json.loads(destination.read_text())
        digest = hashlib.pbkdf2_hmac("sha256", password, bytes.fromhex(current["salt"]), 600000)
        if secrets.compare_digest(digest.hex(), current["digest"]):
            return
    except (OSError, ValueError, TypeError, KeyError):
        pass
    salt = secrets.token_bytes(32)
    config = {"salt": salt.hex(), "digest": hashlib.pbkdf2_hmac("sha256", password, salt, 600000).hex(),
              "generation": secrets.token_hex(32)}
    fd, name = tempfile.mkstemp(dir=destination.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(config, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, destination)
    finally:
        Path(name).unlink(missing_ok=True)

if __name__ == "__main__":
    main()
