"""Install an opt-in Groq API key on the bot host without logging credentials.

The deploy workflow sends a GitHub Actions secret over an already authenticated
SSH stdin stream. This script never prints the secret or unrelated .env values.
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ENV_FILE = Path("/home/ubuntu/chzzk-bot/.env")
ALLOWED_KEYS = frozenset(("GROQ_API_KEY", "NOTICE_AI_ENABLED"))


def install(values, path=ENV_FILE):
    if (not isinstance(values, dict) or set(values) != ALLOWED_KEYS
            or values.get("NOTICE_AI_ENABLED") != "1"):
        raise ValueError("Unexpected AI configuration")
    secret = values.get("GROQ_API_KEY")
    if (not isinstance(secret, str) or len(secret) > 250
            or not re.fullmatch(r"gsk_[A-Za-z0-9_-]{12,}", secret)):
        raise ValueError("Invalid Groq credential format")
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise ValueError("Expected an existing regular .env")
    lines = path.read_text(encoding="utf-8").splitlines()
    output = []
    handled = set()
    for line in lines:
        stripped = line.strip()
        name = stripped.split("=", 1)[0].strip() if "=" in stripped and not stripped.startswith("#") else ""
        if name in ALLOWED_KEYS:
            if name not in handled:
                output.append(name + "=" + values[name])
                handled.add(name)
        else:
            output.append(line)
    for name in ("GROQ_API_KEY", "NOTICE_AI_ENABLED"):
        if name not in handled:
            output.append(name + "=" + values[name])
    fd, temp = tempfile.mkstemp(prefix=".env.groq.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("\n".join(output) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


if __name__ == "__main__":
    try:
        install(json.load(sys.stdin))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        print("Groq configuration rejected (credentials never displayed)", file=sys.stderr)
        raise SystemExit(1)
    print("GROQ_CONFIGURED enabled=true key_hidden=true")
