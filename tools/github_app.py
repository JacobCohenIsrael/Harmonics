"""Optional GitHub App identity for a private station. No human-token fallback."""
from datetime import datetime
import http.client
import json
import os
import re
import subprocess
import time

from board_connections import ReadError, TemporaryReadError, require, temporary_workspace
import project


PERMISSIONS = {"contents": "write", "pull_requests": "write", "checks": "read", "statuses": "read"}
FIELDS = {"app_id", "installation_id", "repository_id"}


def signed_token(key, app_id, now):
    try:
        import jwt
        return jwt.encode({"iss": str(app_id), "iat": now-60, "exp": now+480}, key, algorithm="RS256")
    except ImportError:
        raise ReadError("Install the optional GitHub App requirements first") from None
    except Exception:
        raise ReadError("Cannot sign GitHub App request. Check the private key") from None


def request(path, jwt, body=None):
    # Fixed origin, no redirects, no credential in arguments, URLs or diagnostics.
    conn = http.client.HTTPSConnection("api.github.com", timeout=20)
    try:
        headers = {"Authorization": "Bearer " + jwt, "Accept": "application/vnd.github+json",
                   "Content-Type": "application/json", "User-Agent": "Harmonics"}
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body).encode(), headers)
        response = conn.getresponse()
        if response.status == 429 or response.status >= 500:
            raise TemporaryReadError("Temporary GitHub authentication failure")
        require(response.status == (200 if body is None else 201), "GitHub App authentication refused")
        return json.loads(response.read(100_000))
    finally:
        conn.close()


class Installation:
    def __init__(self, config, repo):
        require(isinstance(config, dict) and set(config) == FIELDS
                and all(type(v) is int and v > 0 for v in config.values())
                and re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", repo)
                and repo.split("/")[1] not in (".", ".."), "Invalid GitHub App policy")
        self.config, self.repo = dict(config), repo
        self.token, self.until = None, 0

    def credential(self):
        now = int(time.time())
        if self.token and now < self.until:
            return self.token
        cfg = self.config
        folder = project.HOME / "github"
        key = folder / f'app-{cfg["app_id"]}.pem'
        require(key.is_file() and not key.is_symlink() and folder.resolve() == project.HOME.resolve()/"github"
                and project.ROOT not in key.resolve().parents, "Expected a private key outside the checkout")
        require(os.name == "nt" or key.stat().st_mode & 0o077 == 0, "Restrict App key to its owner")
        jwt = signed_token(key.read_bytes(), cfg["app_id"], now)
        install = request(f"/repos/{self.repo}/installation", jwt)
        require(install["id"] == cfg["installation_id"] and install["app_id"] == cfg["app_id"]
                and not install.get("suspended_at") and install["repository_selection"] == "selected",
                "Expected the configured selected-repository installation")
        payload = dict(repository_ids=[cfg["repository_id"]], permissions=PERMISSIONS)
        response = request(f'/app/installations/{cfg["installation_id"]}/access_tokens', jwt, payload)
        repos = response.get("repositories") or []
        permissions = dict(response["permissions"])
        expires = datetime.fromisoformat(response["expires_at"])
        require(len(repos) == 1 and repos[0]["id"] == cfg["repository_id"]
                and repos[0]["full_name"] == self.repo and repos[0]["private"] is True
                and permissions.pop("metadata", "read") == "read" and permissions == PERMISSIONS
                and expires.tzinfo is not None and now+120 < expires.timestamp() <= now+3900
                and isinstance(response["token"], str) and response["token"].strip(),
                "Unexpected GitHub App token scope or lifetime")
        self.token, self.until = response["token"], expires.timestamp()-90
        return self.token

    def run(self, args, data, timeout):
        require(args[0] == "gh", "Installation credentials are only for GitHub CLI")
        keep = "SYSTEMROOT WINDIR PATH PATHEXT TEMP TMP TMPDIR LANG LC_ALL".split()
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        with temporary_workspace("harmonics-gh-") as cwd:
            env.update(GH_TOKEN=self.credential(), GH_HOST="github.com", GH_CONFIG_DIR=cwd,
                       GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
            return subprocess.run(args, input=data, cwd=cwd, check=True, timeout=timeout, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout

class BrokerToken(Installation):
    """An operator-managed broker can rotate a single-repo installation token instead."""

    def __init__(self, repository_id, repo):
        self.repository_id, self.repo = repository_id, repo
        self.token = None

    def credential(self):
        folder = project.HOME / "github"
        path = folder / f"repo-{self.repository_id}.token"
        require(path.is_file() and not path.is_symlink() and folder.resolve() == project.HOME.resolve()/"github"
                and project.ROOT not in path.resolve().parents, "Missing private broker token")
        require(os.name == "nt" or path.stat().st_mode & 0o077 == 0, "Restrict token to its owner")
        token = path.read_text(encoding="ascii").strip()
        require(token and token.isprintable(), "Invalid broker token")
        if token != self.token:
            page = request("/installation/repositories?per_page=2", token)
            repos = page["repositories"]
            require(page["total_count"] == len(repos) == 1 and repos[0]["id"] == self.repository_id
                    and repos[0]["full_name"] == self.repo and repos[0]["private"] is True,
                    "Expected a single-repository installation token")
            self.token = token
        return token
