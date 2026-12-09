"""Run Feishu CLI commands with the backend container's app credentials."""

import json
import os
import subprocess
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


class FeishuCliError(RuntimeError):
    pass


def _has_app_credentials() -> bool:
    if os.getenv("LARKSUITE_CLI_APP_ID") and os.getenv("LARKSUITE_CLI_APP_SECRET"):
        return True
    config_dir = os.getenv("LARKSUITE_CLI_CONFIG_DIR")
    return bool(config_dir and (Path(config_dir) / "config.json").is_file())


def run_feishu_cli(*args: str) -> dict:
    """Call Feishu as the configured app, without an interactive user login."""
    if not _has_app_credentials():
        raise FeishuCliError("Feishu application credentials are missing")
    try:
        result = subprocess.run(
            ["lark-cli", *args, "--as", "bot", "--json"],
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        )
        payload = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        # CLI output can contain workspace data. Keep it out of deployment logs.
        raise FeishuCliError("Feishu CLI request failed") from exc
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise FeishuCliError("Feishu CLI returned an unsuccessful response")
    return payload


def _verify_deployment() -> None:
    try:
        with urlopen("https://open.feishu.cn/open-apis/task/v2/tasklists?page_size=1", timeout=8):
            pass
    except HTTPError as exc:
        try:
            rejection = json.loads(exc.read(4096))
        except ValueError:
            rejection = {}
        if not isinstance(rejection, dict) or rejection.get("code") != 99991661:
            print(f"::warning::Feishu Task API returned HTTP {exc.code} from the backend container.")
            return
    except (OSError, URLError):
        print("::warning::Feishu Task API is unreachable from the backend container.")
        return
    print("[deploy] Feishu Task API is reachable from the TopicLab backend container.")

    if not _has_app_credentials():
        print("::warning::Feishu app credentials are missing. Authenticated task access was not verified.")
        return
    try:
        run_feishu_cli("task", "tasklists", "list", "--page-size", "1")
    except FeishuCliError:
        print("::warning::Feishu authentication or task-list read permission could not be verified.")
        return
    print("[deploy] TopicLab backend verified Feishu task-list access with the app identity.")


if __name__ == "__main__":
    _verify_deployment()
