"""Preflight the optional server-managed mail file before replacing containers."""
from pathlib import Path
import re
import stat


def check(path):
    if not path.exists():
        return
    if not path.is_file() or path.is_symlink() or stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise SystemExit("SSO mail file must be a regular file with mode 0600")
    config = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition("=")
        if key in config or key not in {
                "SSO_MAIL_SENDER", "SSO_MAIL_PASSWORD", "GAIA_MAIL_SENDER", "GAIA_MAIL_PASSWORD",
                "SSO_MAIL_CODE_SECRET", "SSO_MAIL_REQUIRED_ORIGINS"}:
            raise SystemExit("Unexpected or duplicate SSO mail setting")
        config[key] = value
    if "SSO_MAIL_REQUIRED_ORIGINS" not in config:
        raise SystemExit("Missing SSO mail origins setting")
    origins = config["SSO_MAIL_REQUIRED_ORIGINS"]
    if not origins and len(config) == 1:
        return
    if ((origins and any(not re.fullmatch(r"https://[a-z0-9.-]+", o) for o in origins.split(",")))
            or config.get("SSO_MAIL_SENDER") != "welcome@auth.tashan.ac.cn"
            or config.get("GAIA_MAIL_SENDER") != "notice@gaia.tashan.ac.cn"
            or config.get("SSO_MAIL_PASSWORD") == config.get("GAIA_MAIL_PASSWORD")
            or not re.fullmatch(r"[A-Za-z0-9]{10,20}", config.get("GAIA_MAIL_PASSWORD", ""))
            or not re.fullmatch(r"[A-Za-z0-9]{10,20}", config.get("SSO_MAIL_PASSWORD", ""))
            or not re.fullmatch(r"[a-zA-Z0-9_-]{43,}", config.get("SSO_MAIL_CODE_SECRET", ""))):
        raise SystemExit("Invalid SSO mail settings, check the server mail file")


if __name__ == "__main__":
    check(Path("/etc/tashan/sso-mail.env"))
