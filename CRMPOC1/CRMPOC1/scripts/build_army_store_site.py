"""Builds the Army Appliance Store application page that is shown on the INDcool website (www.indcool.in/army-store/),
and optionally uploads it to the website server.

The page is plain HTML. It looks and works like the CRM's own page, but its address is the website's, and every answer it
collects is sent to the CRM, which keeps all the data. Links look like  https://www.indcool.in/army-store/?c=<code>.

  py scripts/build_army_store_site.py              builds into scripts/army_store_site/build/
  py scripts/build_army_store_site.py --upload     also uploads it to the website server (needs scripts/website-server.env)
  py scripts/build_army_store_site.py --api http://localhost:8010   point the page at another CRM (a local test)

Deploy the CRM first: the page only works once the CRM has the Army Store application API.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = HERE / "army_store_site"
OUT = SITE / "build"
LOGO = HERE.parent / "ui" / "src" / "assets" / "indcool-logo-tagline.jpg"
PORTRAIT = HERE.parent / "ui" / "src" / "assets" / "maj-gen-padhi.jpg"
ENV = HERE / "website-server.env"
REMOTE_DIR = "/var/www/indcool.in/public_html/public/army-store"  # the website's web root is public_html/public


def build(api: str) -> Path:
    html = (SITE / "index.template.html").read_text(encoding="utf-8")
    geo = (SITE / "geo.json").read_text(encoding="utf-8")
    html = html.replace("__API__", api.rstrip("/")).replace("__GEO__", geo)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.html").write_text(html, encoding="utf-8")
    shutil.copyfile(LOGO, OUT / "indcool-logo.jpg")
    shutil.copyfile(PORTRAIT, OUT / "maj-gen-padhi.jpg")
    return OUT


def read_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip()
    return values


def upload(folder: Path) -> None:
    import paramiko

    cfg = read_env()
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(cfg["WEBSITE_SSH_HOST"], port=int(cfg.get("WEBSITE_SSH_PORT") or 22), username=cfg["WEBSITE_SSH_USER"],
                   password=cfg.get("WEBSITE_SSH_PASSWORD") or None, timeout=30)
    try:
        sftp = client.open_sftp()
        try:
            sftp.mkdir(REMOTE_DIR)
        except OSError:
            pass  # it exists already
        for f in ("index.html", "indcool-logo.jpg", "maj-gen-padhi.jpg"):
            sftp.put(str(folder / f), f"{REMOTE_DIR}/{f}")
            print("uploaded", f)
        sftp.close()
    finally:
        client.close()
    print("Done: https://www.indcool.in/army-store/?c=<your link code>")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="https://indcoolapplainces.com", help="the CRM address the page sends its data to")
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()
    folder = build(args.api)
    print("built:", folder)
    if args.upload:
        if args.api != "https://indcoolapplainces.com":
            print("Refusing to upload a page that points at", args.api)
            return 1
        upload(folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
