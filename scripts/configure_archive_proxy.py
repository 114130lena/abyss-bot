"""Install protected gallery route without changing other Caddy routes."""
import os
import re
import subprocess
import sys
from pathlib import Path

def main():
    password=sys.stdin.read()
    if not password or len(password)>200 or "\n" in password:
        raise SystemExit("Invalid archive secret")
    hashed=subprocess.check_output(["caddy","hash-password"],input=password+"\n",text=True).strip()
    if not hashed.startswith("$2"):
        raise SystemExit("Unexpected Caddy password hash")
    path=Path("/etc/caddy/Caddyfile")
    original=path.read_text()
    raw=re.sub(r"(?ms)^    # ABYSS_ARCHIVE_BEGIN\n.*?^    # ABYSS_ARCHIVE_END\n","",original)
    domain=re.compile(r"(?m)^\s*(?:https://)?abyss-youtube\.duckdns\.org\s*\{\s*\n")
    matches=list(domain.finditer(raw))
    if len(matches)!=1:
        raise SystemExit("Expected existing unique HTTPS host block; no changes made")
    block=("    # ABYSS_ARCHIVE_BEGIN\n"
           "    handle_path /fanart-archive/* {\n"
           "        basicauth {\n"
           "            archive "+hashed+"\n"
           "        }\n"
           "        reverse_proxy 127.0.0.1:18765 {\n"
           "            header_up Host 127.0.0.1:18765\n"
           "        }\n"
           "    }\n"
           "    # ABYSS_ARCHIVE_END\n")
    pos=matches[0].end()
    candidate=raw[:pos]+block+raw[pos:]
    temp=path.with_name("Caddyfile.archive-candidate")
    try:
        temp.write_text(candidate)
        os.chmod(temp,0o600)
        subprocess.run(["caddy","validate","--config",str(temp),"--adapter","caddyfile"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        path.write_text(candidate)
        try:
            subprocess.run(["systemctl","reload","caddy"],check=True)
        except subprocess.CalledProcessError:
            path.write_text(original)
            subprocess.run(["systemctl","reload","caddy"],check=True)
            raise
    finally:
        temp.unlink(missing_ok=True)
    print("ARCHIVE_PROXY_CONFIGURED")

if __name__=="__main__":
    main()
