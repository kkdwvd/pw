#!/usr/bin/env python3
"""Exercise pw-apply against a local Patchwork HTTP fixture and disposable Git repo."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


PW_APPLY = Path(__file__).resolve().parents[1] / "pw-apply"
MSGID = "20260916181001.201787-1-usama.arif@linux.dev"


class ApplyURLTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pw-apply-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        home = self.root / "home"
        home.mkdir()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        check = bin_dir / "pw-check"
        check.write_text("#!/bin/sh\nexit 0\n")
        check.chmod(0o755)
        self.env = {
            **os.environ,
            "HOME": str(home),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test Maintainer")
        self.git("config", "user.email", "maintainer@example.com")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", "/dev/null")
        (self.repo / "file").write_text("base\n")
        self.git("add", "file")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()
        (self.repo / "file").write_text("base\nchange\n")
        self.git("commit", "-qam", "Synthetic patch")
        self.mbox = self.git("format-patch", "-1", "--stdout").replace(
            "\n\n", f"\nMessage-ID: <{MSGID}>\n\n", 1
        )
        self.git("reset", "--hard", self.base)

        self.requests = []
        self.fail_lookup = False
        self.wrong_message = False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                query = parse_qs(url.query, keep_blank_values=True)
                fixture.requests.append((url.path, query))
                path = url.path
                if path.startswith("/api/"):
                    path = path.removeprefix("/api/")
                    for version in ("1.1/", "1.2/"):
                        path = path.removeprefix(version)
                    metadata = {
                        "id": 7,
                        "msgid": f"<{MSGID}>",
                        "series": [{"id": 42}],
                    }
                    if path in ("patches/", "covers/"):
                        if fixture.fail_lookup:
                            self.send_error(503)
                            return
                        matches = (
                            query.get("project", ["netdevbpf"]) == ["netdevbpf"]
                            and query.get("msgid") == [MSGID]
                            and not fixture.wrong_message
                        )
                        # A server ignoring the msgid filter must not select
                        # an unrelated first result.
                        body = [{"msgid": "<other@example.com>", "series": [{"id": 99}]}]
                        if matches:
                            body.append(metadata)
                    elif path in ("patches/7/", "covers/7/"):
                        body = metadata
                    elif path == "series/42/":
                        body = {
                            "name": "Synthetic patch",
                            "patches": [{"id": 7, "name": "Synthetic patch"}],
                            "cover_letter": None,
                            "submitter": {"name": "Test Author"},
                            "version": 1,
                            "received_all": True,
                            "date": "2020-01-01T00:00:00",
                            "mbox": f"{fixture.server_url}/series/42/mbox/",
                        }
                    else:
                        self.send_error(404)
                        return
                    body = json.dumps(body)
                    content_type = "application/json"
                elif path == "/series/42/mbox/":
                    body = fixture.mbox
                    content_type = "text/plain"
                else:
                    # Human-facing routes succeed with HTML, never JSON.
                    body = "<!DOCTYPE html>\n<html>Patchwork</html>\n"
                    content_type = "text/html"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.server_url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=15,
        ).stdout

    def apply(self, *args):
        return subprocess.run(
            [str(PW_APPLY), "-M", "-P", "-N", "-T", *args],
            cwd=self.repo, env=self.env, text=True, capture_output=True, timeout=15,
        )

    def assert_applied(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.repo / "file").read_text(), "base\nchange\n")
        self.assertEqual(self.git("rev-list", "--count", "HEAD").strip(), "2")
        self.assertEqual(self.git("branch", "--format=%(refname:short)").strip(), "main")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue(all(
            path.startswith("/api/") or path == "/series/42/mbox/"
            for path, _ in self.requests
        ), self.requests)

    def assert_unchanged(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base)
        self.assertEqual(self.git("branch", "--format=%(refname:short)").strip(), "main")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_patch_url_without_configuration(self):
        self.assert_applied(self.apply("-c", f"{self.server_url}/project/netdevbpf/patch/{MSGID}/"))

    def test_url_overrides_configured_server_and_project(self):
        self.git("config", "pw.server", "http://127.0.0.1:1/api/1.1/")
        self.git("config", "pw.project", "netdev")
        self.assert_applied(self.apply("-c", f"{self.server_url}/project/netdevbpf/patch/{MSGID}/"))

    def test_cover_url_with_encoded_message_id(self):
        encoded = MSGID.replace("@", "%40")
        self.assert_applied(self.apply("-c", f"{self.server_url}/project/netdevbpf/cover/{encoded}/"))

    def test_numeric_patch_url(self):
        self.assert_applied(self.apply("-c", f"{self.server_url}/project/netdevbpf/patch/7/"))

    def test_numeric_cover_url(self):
        self.assert_applied(self.apply("-c", f"{self.server_url}/project/netdevbpf/cover/7/"))

    def test_series_url(self):
        self.assert_applied(self.apply("-c", f"{self.server_url}/series/42/"))

    def test_series_query(self):
        self.assert_applied(self.apply("-c", f"{self.server_url}/project/netdevbpf/list/?series=42"))

    def test_legacy_url_uses_configured_project(self):
        self.git("config", "pw.project", "netdevbpf")
        self.assert_applied(self.apply("-c", f"{self.server_url}/patch/{MSGID}/"))
        self.assertEqual(self.requests[0][1]["project"], ["netdevbpf"])

    def test_legacy_url_without_configuration(self):
        self.assert_applied(self.apply("-c", f"{self.server_url}/patch/{MSGID}/"))

    def test_configured_server_forms(self):
        for suffix in ("", "/", "/api", "/api/", "/api/1.1/", "/api/1.2/"):
            with self.subTest(suffix=suffix):
                self.git("reset", "--hard", self.base)
                self.requests.clear()
                self.git("config", "pw.server", self.server_url + suffix)
                self.assert_applied(self.apply("-s", "42"))

    def test_no_matching_message_does_not_change_repository(self):
        self.wrong_message = True
        result = self.apply("-c", f"{self.server_url}/project/netdevbpf/patch/{MSGID}/")
        self.assert_unchanged(result)
        self.assertIn("REST API returned no matching series", result.stderr)

    def test_lookup_failure_does_not_change_repository(self):
        self.fail_lookup = True
        result = self.apply("-c", f"{self.server_url}/project/netdevbpf/patch/{MSGID}/")
        self.assert_unchanged(result)
        self.assertIn("failed to fetch patch or cover metadata", result.stderr)


if __name__ == "__main__":
    unittest.main()
