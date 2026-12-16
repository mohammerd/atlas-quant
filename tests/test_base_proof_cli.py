import json
import os
import stat
import sys

from atlas_quant import cli


def test_proof_cli_creates_and_verifies_private_bundle(tmp_path, monkeypatch, capsys):
    source = tmp_path / "research-record.json"
    output = tmp_path / "proofs" / "research-proof.json"
    source.write_text(
        json.dumps({"run_id": "atlas-run-001", "dataset_sha256": "ab" * 32}),
        encoding="utf-8",
    )

    monkeypatch.setattr(sys, "argv", [
        "atlas", "proof", "create",
        "--input", str(source),
        "--output", str(output),
    ])
    assert cli.main() == 0
    created = json.loads(capsys.readouterr().out)
    bundle = json.loads(output.read_text(encoding="utf-8"))

    assert created["on_chain_anchor_created"] is False
    assert created["proof_bundle_is_private"] is True
    assert created["commitment"] == bundle["commitment"]
    assert len(bundle["salt_hex"]) == 64
    if os.name == "posix":
        assert stat.S_IMODE(output.stat().st_mode) == 0o600

    monkeypatch.setattr(sys, "argv", ["atlas", "proof", "verify", "--input", str(output)])
    assert cli.main() == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["valid"] is True


def test_proof_cli_verification_fails_after_payload_tampering(tmp_path, monkeypatch, capsys):
    source = tmp_path / "research-record.json"
    output = tmp_path / "research-proof.json"
    source.write_text(json.dumps({"run_id": "atlas-run-002"}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "atlas", "proof", "create", "--input", str(source), "--output", str(output)
    ])
    assert cli.main() == 0
    capsys.readouterr()

    bundle = json.loads(output.read_text(encoding="utf-8"))
    bundle["payload"]["run_id"] = "tampered-run"
    output.write_text(json.dumps(bundle), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["atlas", "proof", "verify", "--input", str(output)])
    assert cli.main() == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False


def test_proof_cli_does_not_overwrite_existing_bundle(tmp_path, monkeypatch, capsys):
    source = tmp_path / "research-record.json"
    output = tmp_path / "research-proof.json"
    source.write_text(json.dumps({"run_id": "atlas-run-003"}), encoding="utf-8")
    output.write_text("preserve-me", encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "atlas", "proof", "create", "--input", str(source), "--output", str(output)
    ])
    assert cli.main() == 2
    assert output.read_text(encoding="utf-8") == "preserve-me"
