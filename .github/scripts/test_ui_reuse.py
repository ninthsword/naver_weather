"""Offline checks for the screen evidence boundary."""

import hashlib
import io
import json
import os
import subprocess
import sys
import unittest
import zipfile
from contextlib import nullcontext
from unittest.mock import Mock, patch

import ui_reuse as ui


def bundle(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return stream.getvalue()


class DownloadTests(unittest.TestCase):
    host = "productionresultssa1.blob.core.windows.net"

    def setUp(self):
        self.enterContext(patch.dict(os.environ, GH_TOKEN="sentinel"))
        httpx = Mock()
        self.enterContext(patch.dict(sys.modules, {"httpx": httpx}))
        self.stream = httpx.stream
        self.response = Mock(status_code=200, headers={})
        self.response.iter_raw.return_value = [b"bo", b"dy"]
        self.stream.return_value = nullcontext(self.response)

    def redirect(self, location):
        redirect = Mock(status_code=302, headers={"Location": location, "Set-Cookie": "test=1"})
        self.stream.side_effect = [nullcontext(redirect), nullcontext(self.response)]

    def test_public(self):
        self.assertEqual(ui.download("commits/merge/pulls", public=True), b"body")
        request = self.stream.call_args
        self.assertEqual(request.args, ("GET", f"https://api.github.com/repos/{ui.REPO}/commits/merge/pulls"))
        self.assertTrue(request.kwargs["headers"]["User-Agent"])
        self.assertNotIn("Authorization", request.kwargs["headers"])

    def test_signed_storage(self):
        location = f"https://{self.host}/zip?signature=example"
        self.redirect(location)
        self.assertEqual(ui.download("actions/artifacts/7/zip", archive=True), b"body")
        first, second = self.stream.call_args_list
        self.assertEqual(first.kwargs["headers"]["Authorization"], "Bearer sentinel")
        self.assertEqual(second.args, ("GET", location))
        self.assertNotIn("Authorization", second.kwargs["headers"])
        self.assertNotIn("Cookie", second.kwargs["headers"])
        self.assertNotIn("cookies", second.kwargs)
        for request in (first, second):
            self.assertFalse(request.kwargs["follow_redirects"])
            self.assertFalse(request.kwargs["trust_env"])
            self.assertEqual(request.kwargs["timeout"], 8)

    def test_invalid_redirect(self):
        for url in [f"http://{self.host}/zip", f"https://{self.host}.invalid/zip",
                    f"https://user@{self.host}/zip", f"https://{self.host}:123/zip",
                    "https://other.blob.core.windows.net/zip"]:
            self.redirect(url)
            with self.subTest(url=url), self.assertRaises(ValueError):
                ui.download("archive", archive=True)
        self.assertTrue(all(c.args[1].startswith("https://api.github.com/") for c in self.stream.call_args_list))

    def test_no_second_redirect(self):
        self.redirect(f"https://{self.host}/zip?signature=example")
        self.response.status_code = 302
        with self.assertRaises(ValueError):
            ui.download("archive", archive=True)
        self.assertEqual(self.stream.call_count, 2)

    def test_reject_incomplete(self):
        for status, link in [(302, None), (403, None), (200, "next")]:
            self.response.status_code = status
            self.response.headers = {"Link": link} if link else {}
            with self.assertRaises(ValueError):
                ui.download("runs")
        self.response.headers = {}
        with patch.object(ui, "LIMIT", 3), self.assertRaises(ValueError):
            ui.download("archive", archive=True)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GITHUB_EVENT_NAME="push",
                                     GITHUB_REF="refs/heads/master", GITHUB_SHA="merge",
                                     GITHUB_RUN_ID="99", GITHUB_RUN_ATTEMPT="1",
                                     GITHUB_REPOSITORY=ui.REPO))
        self.state = dict(tree="tree", parents=["base", "head"], image="ubuntu",
                          version="1", python="3", node="24", ha="2026", playwright="1", chromium="2")
        self.files = dict.fromkeys(ui.FILES, b"\x89PNG\r\n\x1a\nimage")
        self.files["proof.json"] = ui.proof(self.state, 45, 88)
        self.files["home-assistant.log"] = b"log"
        self.data = bundle(self.files)
        repo = {"full_name": ui.REPO}
        self.pr = dict(number=45, state="closed", merged_at="2026-01-01T00:00:00Z",
                       merge_commit_sha="merge", base=dict(repo=repo, ref="master", sha="base"),
                       head=dict(repo=repo, sha="head"))
        success = dict(status="completed", conclusion="success")
        self.workflow_run = dict(**success, id=88, workflow_id=ui.WORKFLOW_ID, path=ui.WORKFLOW,
                        repository=repo, head_repository=repo, head_sha="head", event="pull_request",
                        run_attempt=1, updated_at="2026-01-01T00:00:00Z", pull_requests=[])
        self.screen = dict(**success, name=ui.SCREEN)
        self.job = dict(**success, name="Home Assistant 2026.10.0 screens", run_id=88, run_attempt=1,
                        steps=[self.screen, dict(**success, name=ui.PRODUCE)])
        self.artifact = dict(id=7, name="ui-check-88-1", expired=False, size_in_bytes=len(self.data),
                             expires_at="2099-01-01T00:00:00Z", workflow_run=dict(id=88, head_sha="head"),
                             digest="sha256:" + hashlib.sha256(self.data).hexdigest())
        self.responses = {
            "commits/merge/pulls": [self.pr],
            "actions/runs/99": dict(workflow_id=ui.WORKFLOW_ID, head_sha="merge",
                                    created_at="2026-01-01T00:01:00Z"),
            f"actions/workflows/{ui.WORKFLOW_ID}/runs?event=pull_request&head_sha=head":
                dict(total_count=1, workflow_runs=[self.workflow_run]),
            "actions/runs/88/attempts/1/jobs": dict(total_count=1, jobs=[self.job]),
            "actions/runs/88/artifacts": dict(total_count=1, artifacts=[self.artifact]),
        }
        self.enterContext(patch.object(ui, "download", side_effect=self.download))

    def download(self, path, *, public=False, archive=False):
        self.assertEqual(public, path == "commits/merge/pulls")
        if archive:
            self.assertEqual(path, "actions/artifacts/7/zip")
            return self.data
        return json.dumps(self.responses[path]).encode()

    def test_match(self):
        self.assertEqual(ui.lookup(self.state), 88)

    def test_uncertain(self):
        for record, key, value in [
            (os.environ, "GITHUB_REF", "refs/tags/master"),
            (os.environ, "GITHUB_EVENT_NAME", "pull_request"),
            (self.responses, "commits/merge/pulls", [self.pr, self.pr]),
            (self.pr, "merged_at", None), (self.pr, "merge_commit_sha", "other"),
            (self.pr, "number", 46), (self.pr["base"], "sha", "other"),
            (self.pr["head"], "repo", {"full_name": "fork"}),
            (self.workflow_run, "run_attempt", 2), (self.workflow_run, "conclusion", "failure"),
            (self.workflow_run, "workflow_id", 1), (self.workflow_run, "head_sha", "other"),
            (self.workflow_run, "updated_at", "2027-01-01T00:00:00Z"),
            (self.job, "conclusion", "failure"), (self.screen, "conclusion", "skipped"),
            (self.artifact, "expired", True), (self.artifact, "expires_at", "2020-01-01T00:00:00Z"),
            (self.artifact, "digest", "wrong"), (self.artifact, "name", "ui-check-88-2"),
            (self.artifact, "workflow_run", {"id": 9}),
        ]:
            with self.subTest(key=key), patch.dict(record, {key: value}), self.assertRaises(ValueError):
                ui.lookup(self.state)
        for response in self.responses.values():
            if isinstance(response, dict) and "total_count" in response:
                with patch.dict(response, total_count=2), self.assertRaises(ValueError):
                    ui.lookup(self.state)

    def test_drift(self):
        for key in self.state:
            changed = ["head", "base"] if key == "parents" else "other"
            with self.subTest(key=key), self.assertRaises(ValueError):
                ui.lookup({**self.state, key: changed})

    def test_archive(self):
        missing = self.files.copy()
        del missing["01-home.png"]
        for data in [
            b"broken", bundle(missing), bundle({**self.files, "../other": b"x"}),
            bundle({**self.files, "proof.json": b"x" * 4097}),
            bundle({**self.files, "home-assistant.log": b""}),
            bundle({**self.files, "01-home.png": b"bad"}),
        ]:
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                ui.verify_archive(data, digest, self.files["proof.json"])

    def test_no_signal_on_timeout(self):
        with patch.object(ui, "snapshot", return_value=self.state), patch.object(
            ui, "download", side_effect=TimeoutError
        ), patch.object(ui.sys, "argv", ["script", "lookup"]), patch("builtins.open") as output:
            with self.assertRaises(TimeoutError):
                ui.main()
            output.assert_not_called()

    def test_child_isolation(self):
        with patch.dict(os.environ, GH_TOKEN="sentinel"), patch.object(subprocess, "run") as run:
            run.side_effect = [
                subprocess.CompletedProcess([], 0, stdout="merge"),
                subprocess.CompletedProcess([], 0, stdout="parent a\nparent b"),
                subprocess.CalledProcessError(1, "diff"),
            ]
            with self.assertRaises(subprocess.CalledProcessError):
                ui.snapshot()
            self.assertEqual([invocation.args[0][1] for invocation in run.call_args_list],
                             ["rev-parse", "cat-file", "diff"])
            for invocation in run.call_args_list:
                self.assertNotIn("GH_TOKEN", invocation.kwargs["env"])
                self.assertEqual(invocation.kwargs["stdout"], subprocess.PIPE)
                self.assertEqual(invocation.kwargs["stderr"], subprocess.DEVNULL)

    def test_checkout(self):
        with patch.dict(os.environ, GITHUB_RUN_ATTEMPT="2"), self.assertRaises(ValueError):
            ui.snapshot()
        for headers in ("parent base", "parent a\nparent b\nparent c"):
            with patch.object(ui, "command", side_effect=["merge", headers]), self.assertRaises(ValueError):
                ui.snapshot()
        with patch.object(ui, "command", side_effect=["merge", "parent a\nparent b"]), patch.object(
            subprocess, "run", side_effect=subprocess.CalledProcessError(1, "diff")
        ), self.assertRaises(subprocess.CalledProcessError):
            ui.snapshot()
