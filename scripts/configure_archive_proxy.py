"""Install protected gallery route without changing other Caddy routes."""
import os
import hashlib
import hmac
import json
import pwd
import secrets
import tempfile
import re
import subprocess
import sys
from pathlib import Path

def main():
    password=sys.stdin.read()
    if not password or len(password)>200 or "\n" in password:
        raise SystemExit("Invalid archive secret")
    if len(password.encode("utf-8"))>200:
        raise SystemExit("Invalid archive secret length")
    auth=Path("/etc/abyss-gallery-auth.json")
    user=subprocess.check_output(["systemctl","show","abyss-private-gallery.service","-p","User","--value"],text=True).strip()
    if not user or user=="root":
        raise SystemExit("Gallery service user not available")
    owner=pwd.getpwnam(user)
    previous=None
    try:
        previous=json.loads(auth.read_text())
        check=hashlib.pbkdf2_hmac("sha256",password.encode("utf-8"),bytes.fromhex(previous["salt"]),600000)
        if not hmac.compare_digest(check,bytes.fromhex(previous["digest"])) or len(previous["generation"])!=64 or len(bytes.fromhex(previous["salt"]))!=32:
            previous=None
    except (OSError,ValueError,TypeError,KeyError):
        previous=None
    if previous is None:
        salt=secrets.token_bytes(32)
        config={"salt":salt.hex(),"digest":hashlib.pbkdf2_hmac("sha256",password.encode("utf-8"),salt,600000).hex(),"generation":secrets.token_hex(32)}
    else:
        config=previous
    with tempfile.NamedTemporaryFile(mode="w",dir=auth.parent,prefix=".abyss-gallery-auth-",delete=False) as f:
        staged=Path(f.name)
        json.dump(config,f)
        os.fchmod(f.fileno(),0o600)
        os.fchown(f.fileno(),owner.pw_uid,owner.pw_gid)
    try:
        staged.replace(auth)
    finally:
        staged.unlink(missing_ok=True)
    path=Path("/etc/caddy/Caddyfile")
    original=path.read_text()
    raw=re.sub(r"(?ms)^    # ABYSS_ARCHIVE_BEGIN\n.*?^    # ABYSS_ARCHIVE_END\n","",original)
    domain=re.compile(r"(?m)^\s*(?:https://)?abyss-youtube\.duckdns\.org\s*\{\s*\n")
    matches=list(domain.finditer(raw))
    if len(matches)!=1:
        raise SystemExit("Expected existing unique HTTPS host block; no changes made")
    block=("    # ABYSS_ARCHIVE_BEGIN\n"
           "    redir /h-square https://114130lena.github.io/abyss-bot/ 302\n"
           "    redir /h-square/ https://114130lena.github.io/abyss-bot/ 302\n"
           "    handle /creator-live.json {\n"
           "        reverse_proxy 127.0.0.1:18765 {\n"
           "            header_up Host 127.0.0.1:18765\n"
           "        }\n"
           "    }\n"
           "    handle_path /fanart-archive/* {\n"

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

