#!/usr/bin/env python3
"""GitHub App sign-in for the factory.

A GitHub App cannot log in to git or gh like a person. It signs a short JSON
Web Token with its private key, trades that for an installation token that
lasts about an hour, and uses the token for git and the GitHub API.

Set two environment variables on the factory PC:

  FACTORY_APP_ID   the App ID shown on the app's General settings page
  FACTORY_APP_KEY  path to the app's private key (.pem), kept outside the repository

Check the setup with:  python factory/app_token.py
"""
import base64
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.error
import urllib.request

API = "https://api.github.com"


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _sign(message, key_path):
    """RS256 signature. Uses the cryptography package if present, else the openssl command."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError:
        try:
            p = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_path],
                               input=message, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError:
            raise RuntimeError("no signing tool found. Run: python -m pip install cryptography")
        if p.returncode != 0:
            raise RuntimeError("openssl could not sign with %s: %s" % (key_path, p.stderr.decode(errors="replace")))
        return p.stdout
    with open(key_path, "rb") as f:
        key = serialization.load_pem_private_key(f.read(), password=None)
    return key.sign(message, padding.PKCS1v15(), hashes.SHA256())


def make_jwt(app_id, key_path, now=None):
    now = int(now if now is not None else time.time())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}, separators=(",", ":")).encode())
    message = header + b"." + claims
    return (message + b"." + _b64(_sign(message, key_path))).decode()


def _http(method, url, bearer):
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None, headers={
        "Authorization": "Bearer " + bearer,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "factory-worker",
    })
    with _open(req) as r:
        return json.loads(r.read().decode())


def _certifi_bundle():
    """Path of the certifi package's certificate list, or None if it is not installed."""
    try:
        import certifi
        return certifi.where()
    except ImportError:
        return None


def _open(req, opener=urllib.request.urlopen, bundle=_certifi_bundle):
    """Open a request, checking GitHub's certificate. Never skips the check.

    Python on Windows trusts the certificates in the Windows store, and fails with
    "certificate has expired" when an old one there has run out even though GitHub's own
    is fine. In that case try once more against the certifi package's current list.
    """
    try:
        return opener(req, timeout=30)
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ssl.SSLCertVerificationError):
            raise
        first = e.reason
    path = bundle()
    if path is None:
        raise RuntimeError(
            "this PC could not verify GitHub's certificate (%s). First check that the PC's date "
            "and time are right. If they are, run: pip install --upgrade certifi   and start again."
            % first)
    try:
        return opener(req, timeout=30, context=ssl.create_default_context(cafile=path))
    except urllib.error.URLError as e:
        raise RuntimeError(
            "this PC could not verify GitHub's certificate, even with the certifi package's list "
            "(%s). Check that the PC's date and time are right, then run: pip install --upgrade "
            "certifi. If a security program inspects web traffic on this PC, its certificate may "
            "be the one that has expired." % e.reason)


class AppAuth:
    """Hands out an installation token for one repository, renewing it before it expires."""

    def __init__(self, app_id, key_path, repo, http=_http, now=time.time):
        if not os.path.exists(key_path):
            raise RuntimeError("FACTORY_APP_KEY points to %s, which does not exist" % key_path)
        self.app_id, self.key_path, self.repo, self.http, self.now = app_id, key_path, repo, http, now
        self._token, self._expires, self._identity = None, 0.0, None

    @classmethod
    def from_env(cls, repo):
        """An AppAuth if both variables are set, else None (the worker then uses the gh login)."""
        app_id, key = os.environ.get("FACTORY_APP_ID"), os.environ.get("FACTORY_APP_KEY")
        if not app_id and not key:
            return None
        if not (app_id and key):
            raise RuntimeError("set both FACTORY_APP_ID and FACTORY_APP_KEY, or neither")
        return cls(app_id, key, repo)

    def token(self):
        if self._token is None or self.now() > self._expires - 300:
            jwt = make_jwt(self.app_id, self.key_path, self.now())
            install = self.http("GET", "%s/repos/%s/installation" % (API, self.repo), jwt)
            grant = self.http("POST", "%s/app/installations/%s/access_tokens" % (API, install["id"]), jwt)
            self._token = grant["token"]
            self._expires = self.now() + 3600  # GitHub's installation tokens last one hour
        return self._token

    def identity(self):
        """(name, email) that makes commits show as the app's bot."""
        if self._identity is None:
            slug = self.http("GET", API + "/app", make_jwt(self.app_id, self.key_path, self.now()))["slug"]
            name = slug + "[bot]"
            try:
                uid = self.http("GET", "%s/users/%s" % (API, urllib.parse.quote(name)), self.token())["id"]
                email = "%s+%s@users.noreply.github.com" % (uid, name)
            except Exception:
                email = name + "@users.noreply.github.com"
            self._identity = (name, email)
        return self._identity

    def env(self):
        """Environment for git and gh. The token is never put on a command line or in git config files."""
        token = self.token()
        basic = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env = dict(os.environ, GH_TOKEN=token, GIT_TERMINAL_PROMPT="0")
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " + basic)
        return env


def repo_from_url(url):
    """'owner/name' from a GitHub address such as https://github.com/owner/name.git."""
    m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?\s*$", url or "")
    if not m:
        raise RuntimeError("cannot tell the GitHub repository from the address %r. "
                           "Set \"repo\" in factory/config.json to owner/name." % url)
    return "%s/%s" % (m.group(1), m.group(2))


def repo_name(configured, folder):
    """The repository to work on: the configured one, or else the one this clone came from."""
    if configured:
        return configured
    try:
        url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=folder, check=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        raise RuntimeError("\"repo\" is empty in factory/config.json and %s is not a clone with an "
                           "'origin' address. Clone the game's repository, or set \"repo\"." % folder)
    return repo_from_url(url)


def main():
    repo = None
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "config.json"), encoding="utf-8") as f:
            repo = repo_name(json.load(f)["repo"], here)
        auth = AppAuth.from_env(repo)
        if auth is None:
            print("FACTORY_APP_ID and FACTORY_APP_KEY are not set.")
            return 1
        name, email = auth.identity()
        auth.token()
        print("OK: signed in as %s <%s> with access to %s" % (name, email, repo))
        return 0
    except Exception as e:
        print("Sign-in failed for %s: %s" % (repo, e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
