"""Put the Delhivery B2B username and password into the production server's .env and restart the API.
You type them here; the password is not shown on screen and is not saved on this computer.

Usage (from the project root):  py scripts/set_delhivery_credentials.py
"""
from __future__ import annotations

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy  # noqa: E402  (the same server settings as the deploy)


def main() -> int:
    import paramiko

    username = input("Delhivery B2B username: ").strip()
    password = getpass.getpass("Delhivery B2B password (hidden while typing): ")
    environment = input("Which system? Type test or live [test]: ").strip().lower() or "test"
    if not username or not password or environment not in {"test", "live"}:
        print("Nothing changed: username, password and test/live are all needed.")
        return 1
    if any(c in username + password for c in "\r\n'"):
        print("Nothing changed: a single quote cannot be used in these values.")
        return 1

    config = deploy.load_config()
    host, user = config["INDCOOL_DEPLOY_HOST"], config["INDCOOL_DEPLOY_USER"]
    ssh_password = config.get("INDCOOL_DEPLOY_PASSWORD", "") or getpass.getpass(f"SSH password for {user}@{host}: ")
    env_path = f"{config['REMOTE_API']}/.env"
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, username=user, password=ssh_password, timeout=30)
    try:
        sftp = client.open_sftp()
        with sftp.open(env_path, "r") as handle:
            lines = handle.read().decode("utf-8").splitlines()
        lines = [line for line in lines if not line.startswith("DELHIVERY_B2B_")]
        lines += [f"DELHIVERY_B2B_USERNAME='{username}'", f"DELHIVERY_B2B_PASSWORD='{password}'", f"DELHIVERY_B2B_ENV={environment}"]
        with sftp.open(env_path, "w") as handle:  # rewrites in place, so owner and permissions stay
            handle.write(("\n".join(lines) + "\n").encode("utf-8"))
        deploy.ssh_run(client, "sudo systemctl restart indcool-api")
    finally:
        client.close()
    print("Saved on the server and the API restarted. Open Delhivery in the CRM and check a pincode.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
