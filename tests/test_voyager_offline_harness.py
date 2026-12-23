"""Boundary tests for the offline verifier and its executable entry point."""

from hashlib import sha256
import json
from pathlib import Path
import runpy
import socket
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "evals/voyager-offline/verify_offline.py"
HARNESS = runpy.run_path(str(SCRIPT))


def test_full_offline_cli_is_deterministic(tmp_path):
    command = [sys.executable, str(SCRIPT), "--json"]
    run = subprocess.run(command, cwd=tmp_path, check=True, capture_output=True, text=True)
    assert run.stdout == subprocess.check_output(command, cwd=tmp_path, text=True)
    report = json.loads(run.stdout)
    assert report["status"] == "PASS"
    assert report["catalog_count"] == 37
    assert report["pit_diffs_verified"] == 5
    assert report["honeypots_verified"] == 2
    assert report["network_blocked"] is True


def test_socket_guard_blocks_and_restores_socket_functions():
    original_socket = socket.socket
    original_connect = socket.create_connection
    with HARNESS["block_network"]():
        for attempt in (socket.socket, lambda: socket.create_connection(("127.0.0.1", 80)),
                        lambda: socket.getaddrinfo("localhost", 80)):
            with pytest.raises(RuntimeError, match="^Offline verification mode: network access blocked$"):
                attempt()
    assert socket.socket is original_socket
    assert socket.create_connection is original_connect


def test_spec_manifest_rejects_tampering_and_has_stable_line_endings(tmp_path):
    spec = tmp_path / "frozen.json"
    spec.write_bytes(b'{"id":"frozen"}\r\n')
    pinned = sha256(b'{"id":"frozen"}\n').hexdigest()
    manifest = tmp_path / "spec-manifest.sha256"
    manifest.write_bytes(f"{pinned}  frozen.json\r\n".encode("ascii"))
    verify = HARNESS["verify_manifest"]
    assert verify(tmp_path, ["frozen.json"], manifest) == sha256(f"{pinned}  frozen.json\n".encode()).hexdigest()
    spec.write_bytes(b'{"id":"modified"}\n')
    with pytest.raises(ValueError, match=r"Spec manifest SHA-256 mismatch for frozen\.json"):
        verify(tmp_path, ["frozen.json"], manifest)


def test_revised_vintage_is_rejected_before_file_read(monkeypatch):
    fixtures = SCRIPT.parent / "fixtures"
    probe = json.loads((fixtures / "probes.json").read_bytes())["same_period_revision"]

    def unexpected_read(path):
        pytest.fail(f"The cutoff should block a read of {path.name}")

    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    with pytest.raises(HARNESS["LookaheadViolation"], match="^LOOKAHEAD_VIOLATION:"):
        HARNESS["read_as_of"](fixtures / "same_period_revision", probe["releases"], probe["as_of"],
                              "latest_revised.json")


@pytest.mark.parametrize("payload", ['{"date":"2026-12-25"}', '{"date":"2026-12-25","value":NaN}'])
def test_missing_and_nan_vintages_stay_missing_until_publication(tmp_path, payload):
    (tmp_path / "as_of.json").write_text(payload, encoding="utf-8")
    (tmp_path / "latest_revised.json").write_text('{"date":"2026-12-25","value":1.002}', encoding="utf-8")
    releases = {"as_of.json": "2026-12-25", "latest_revised.json": "2026-12-26"}
    read_as_of = HARNESS["read_as_of"]
    assert read_as_of(tmp_path, releases, "2026-12-24T23:59:59Z") == {"status": "pending_publication"}
    assert read_as_of(tmp_path, releases, "2026-12-25") == {"status": "missing"}
    assert read_as_of(tmp_path, releases, "2026-12-26")["value"] == 1.002
