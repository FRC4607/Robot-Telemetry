"""The upload server run as a real process on a local port."""

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from conftest import REPO_ROOT

NAME = "MNMI2_Q62_kachow_2026-04-11_14-29-13.hoot"


def _hoot_bytes(size=4096):
    header = b"kachow".ljust(64, b"\x00") + b"\x00" * 6 + (26).to_bytes(2, "little")
    return header + b"\x01" * (size - len(header))


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _multipart(name, data):
    boundary = "----testboundary"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


class Server:
    """A copy of upload_server.py in a temp dir, so its input-logs/ and owlet are isolated."""

    def __init__(self, tmp_path, owlet_exit=None, env=None):
        self.root = tmp_path / "srv"
        self.root.mkdir()
        for f in ("upload_server.py", "keys.py"):
            (self.root / f).write_bytes(open(os.path.join(REPO_ROOT, f), "rb").read())
        if owlet_exit is not None:
            owlet = self.root / "owlet-26.1.0-linuxx86-64"
            owlet.write_text(f"#!/bin/sh\nexit {owlet_exit}\n")
            owlet.chmod(owlet.stat().st_mode | stat.S_IEXEC)
        self.port = _free_port()
        full_env = {k: v for k, v in os.environ.items() if k not in ("UPLOAD_TOKEN", "UPLOAD_ALLOW_UNVALIDATED")}
        full_env.update(env or {})
        self.proc = subprocess.Popen(
            [sys.executable, "upload_server.py", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=self.root, env=full_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                self.get("/api/health")
                return
            except Exception:
                time.sleep(0.05)
        raise RuntimeError("upload server did not start")

    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as r:
            return json.loads(r.read())

    def upload(self, data=None, headers=None, name=NAME):
        body, ctype = _multipart(name, data if data is not None else _hoot_bytes())
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/upload", data=body,
            headers={"Content-Type": ctype, **(headers or {})}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def accepted(self):
        d = self.root / "input-logs"
        return sorted(f for _, _, files in os.walk(d) for f in files) if d.exists() else []

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


@pytest.fixture
def server(tmp_path):
    servers = []

    def factory(**kwargs):
        root = tmp_path / f"s{len(servers)}"
        root.mkdir()
        s = Server(root, **kwargs)
        servers.append(s)
        return s

    yield factory
    for s in servers:
        s.stop()


def test_sigterm_stops_the_server_promptly(server):
    # Review issue 23: server.shutdown() was called on the serving thread and
    # deadlocked; the process was still alive 6 s after SIGTERM.
    s = server(owlet_exit=0)
    s.proc.send_signal(signal.SIGTERM)
    assert s.proc.wait(timeout=5) == 0


def test_valid_upload_is_accepted(server):
    s = server(owlet_exit=0)
    status, body = s.upload()
    assert status == 200 and body["filename"] == NAME
    assert s.accepted() == [NAME]


def test_upload_is_refused_when_owlet_is_missing(server):
    # Review issue 24: a 4 KB file with a plausible header was accepted when
    # the owlet binary was absent.
    s = server(owlet_exit=None)
    assert s.get("/api/health")["content_validation"] is False
    status, body = s.upload()
    assert status == 503
    assert s.accepted() == []


def test_unvalidated_uploads_can_be_allowed_explicitly(server):
    s = server(owlet_exit=None, env={"UPLOAD_ALLOW_UNVALIDATED": "1"})
    assert s.upload()[0] == 200


def test_owlet_rejection_is_still_a_400_and_the_file_is_kept(server):
    s = server(owlet_exit=1)
    status, _ = s.upload()
    assert status == 400 and s.accepted() == []
    kept = os.listdir(s.root / "archive" / "robot-logs")
    assert kept == [NAME.replace(".hoot", "_rejected-processing.hoot")]


def test_token_is_enforced_when_configured(server):
    s = server(owlet_exit=0, env={"UPLOAD_TOKEN": "s3cret"})
    assert s.get("/api/health")["token_required"] is True
    assert s.upload()[0] == 401
    assert s.upload(headers={"X-Upload-Token": "wrong"})[0] == 401
    assert s.accepted() == []
    assert s.upload(headers={"X-Upload-Token": "s3cret"})[0] == 200
    assert s.upload(headers={"Authorization": "Bearer s3cret"}, name=NAME.replace("Q62", "Q63"))[0] == 200


def test_no_token_configured_keeps_the_endpoint_open(server):
    s = server(owlet_exit=0)
    assert s.get("/api/health")["token_required"] is False
    assert s.upload()[0] == 200
