import base64
import json
from datetime import UTC, datetime

import httpx

from investapp.config import get_settings
from investapp.services.app_settings import AppSettingsService

_GITHUB_API = "https://api.github.com"
_BACKUPS_DIR = "backups"


class GitBackupService:
    def __init__(self, token: str, repo: str, username: str) -> None:
        self._token = token
        self._repo = repo          # e.g. "matteo/investapp-backups"
        self._username = username  # subdirectory / identity label
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    @property
    def username(self) -> str:
        return self._username

    def is_configured(self) -> bool:
        return bool(self._token and self._repo)

    # ------------------------------------------------------------------

    def push(self, data: dict) -> str:
        """Commit backup JSON to the repo. Returns the GitHub commit URL."""
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%S")
        filename = f"{self._username}_{timestamp}.json"
        path = f"{_BACKUPS_DIR}/{self._username}/{filename}"
        content_bytes = json.dumps(data, indent=2, ensure_ascii=True).encode()

        existing_sha = self._file_sha(path)
        body: dict = {
            "message": f"backup: {self._username} @ {timestamp}",
            "content": base64.b64encode(content_bytes).decode(),
            "committer": {"name": "InvestApp", "email": "investapp@noreply.local"},
        }
        if existing_sha:
            body["sha"] = existing_sha

        resp = httpx.put(
            f"{_GITHUB_API}/repos/{self._repo}/contents/{path}",
            headers=self._headers,
            json=body,
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()["commit"]["html_url"]

    def list_usernames(self) -> list[str]:
        """Return all user subdirectories found under backups/."""
        resp = httpx.get(
            f"{_GITHUB_API}/repos/{self._repo}/contents/{_BACKUPS_DIR}",
            headers=self._headers,
            timeout=10,
        )
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        return sorted(
            item["name"] for item in resp.json() if item["type"] == "dir"
        )

    def list_backups(self, username: str) -> list[str]:
        """Return backup filenames for a user, newest first."""
        resp = httpx.get(
            f"{_GITHUB_API}/repos/{self._repo}/contents/{_BACKUPS_DIR}/{username}",
            headers=self._headers,
            timeout=10,
        )
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        files = [
            item["name"]
            for item in resp.json()
            if item["type"] == "file" and item["name"].endswith(".json")
        ]
        return sorted(files, reverse=True)

    def pull(self, username: str, filename: str) -> dict:
        """Download and parse a backup file."""
        path = f"{_BACKUPS_DIR}/{username}/{filename}"
        resp = httpx.get(
            f"{_GITHUB_API}/repos/{self._repo}/contents/{path}",
            headers=self._headers,
            timeout=20,
        )
        resp.raise_for_status()
        raw = base64.b64decode(resp.json()["content"].replace("\n", ""))
        return json.loads(raw)

    # ------------------------------------------------------------------

    def _file_sha(self, path: str) -> str | None:
        resp = httpx.get(
            f"{_GITHUB_API}/repos/{self._repo}/contents/{path}",
            headers=self._headers,
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json().get("sha")
        return None


def get_git_backup_service() -> GitBackupService:
    app_settings = AppSettingsService()
    username = app_settings.get("backup_username") or get_settings().auth_username or "default"
    return GitBackupService(
        token=app_settings.get("github_token"),
        repo=app_settings.get("github_repo"),
        username=username,
    )
