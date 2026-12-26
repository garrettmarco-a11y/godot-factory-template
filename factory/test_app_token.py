import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app_token import AppAuth, _open, make_jwt, repo_from_url, repo_name


def unb64(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a test key")
class AppTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.key = os.path.join(self.tmp, "key.pem")
        self.pub = os.path.join(self.tmp, "pub.pem")
        subprocess.run(["openssl", "genrsa", "-out", self.key, "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "rsa", "-in", self.key, "-pubout", "-out", self.pub], check=True, capture_output=True)

    def test_jwt_has_the_app_id_and_a_valid_signature(self):
        header, claims, sig = make_jwt(4242, self.key, now=1000).split(".")
        self.assertEqual(json.loads(unb64(header))["alg"], "RS256")
        self.assertEqual(json.loads(unb64(claims)), {"iat": 940, "exp": 1540, "iss": "4242"})
        sig_file = os.path.join(self.tmp, "sig")
        with open(sig_file, "wb") as f:
            f.write(unb64(sig))
        p = subprocess.run(["openssl", "dgst", "-sha256", "-verify", self.pub, "-signature", sig_file],
                           input=(header + "." + claims).encode(), capture_output=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_token_is_cached_then_renewed_before_it_expires(self):
        clock = [1000.0]
        calls = []

        def http(method, url, bearer):
            calls.append((method, url))
            if url.endswith("/installation"):
                return {"id": 7}
            return {"token": "tok%d" % len(calls)}

        auth = AppAuth(4242, self.key, "o/r", http=http, now=lambda: clock[0])
        first = auth.token()
        self.assertEqual(auth.token(), first)
        self.assertEqual(calls, [("GET", "https://api.github.com/repos/o/r/installation"),
                                 ("POST", "https://api.github.com/app/installations/7/access_tokens")])
        clock[0] += 3400
        self.assertNotEqual(auth.token(), first)

    def test_env_carries_the_token_for_gh_and_git(self):
        auth = AppAuth(4242, self.key, "o/r", http=lambda m, u, b: {"id": 7, "token": "secret"}, now=lambda: 1000.0)
        env = auth.env()
        self.assertEqual(env["GH_TOKEN"], "secret")
        self.assertEqual(base64.b64decode(env["GIT_CONFIG_VALUE_0"].split()[-1]).decode(), "x-access-token:secret")

    def _expired(self):
        import ssl, urllib.error
        return urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate has expired"))

    def test_an_expired_certificate_in_the_pc_store_falls_back_to_certifi(self):
        calls = []

        def opener(req, timeout, context=None):
            calls.append(context)
            if context is None:
                raise self._expired()
            return "response"

        bundle = os.path.join(self.tmp, "bundle.pem")
        import ssl
        pem = ssl.get_default_verify_paths().cafile or ssl.get_default_verify_paths().openssl_cafile
        with open(bundle, "w") as f:
            f.write(open(pem).read() if pem and os.path.exists(pem) else "")
        if os.path.getsize(bundle) == 0:
            self.skipTest("no certificate list on this machine to build a context from")
        self.assertEqual(_open("req", opener=opener, bundle=lambda: bundle), "response")
        self.assertIsNone(calls[0])
        self.assertTrue(calls[1].verify_mode == ssl.CERT_REQUIRED and calls[1].check_hostname)

    def test_without_certifi_the_error_says_what_to_do(self):
        def opener(req, timeout, context=None):
            raise self._expired()

        with self.assertRaises(RuntimeError) as caught:
            _open("req", opener=opener, bundle=lambda: None)
        self.assertIn("pip install --upgrade certifi", str(caught.exception))
        self.assertIn("date", str(caught.exception))

    def test_other_network_errors_are_not_retried(self):
        import urllib.error
        calls = []

        def opener(req, timeout, context=None):
            calls.append(1)
            raise urllib.error.URLError("no route to host")

        with self.assertRaises(urllib.error.URLError):
            _open("req", opener=opener, bundle=lambda: "unused")
        self.assertEqual(len(calls), 1)

    def test_repository_name_is_read_from_a_github_address(self):
        for url in ("https://github.com/owner/my-game.git", "https://github.com/owner/my-game",
                    "git@github.com:owner/my-game.git", "https://github.com/owner/my-game/\n"):
            self.assertEqual(repo_from_url(url), "owner/my-game")
        with self.assertRaises(RuntimeError):
            repo_from_url("https://example.com/owner/my-game.git")

    def test_a_configured_repository_wins_and_an_empty_one_comes_from_origin(self):
        import shutil, subprocess, tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.assertEqual(repo_name("a/b", tmp), "a/b")
        with self.assertRaises(RuntimeError):
            repo_name("", tmp)
        subprocess.run(["git", "init", "-q", tmp], check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner/other-game.git"], cwd=tmp, check=True)
        self.assertEqual(repo_name("", os.path.join(tmp)), "owner/other-game")


if __name__ == "__main__":
    unittest.main()
