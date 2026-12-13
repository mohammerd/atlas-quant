from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import threading
import http.client

from atlas_quant.api import (
    build_dataset_detail,
    build_dataset_inventory,
    create_server,
)
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest
from atlas_quant.models import AssetClass, MarketBar, VolumeType


TOKEN = "atlas-dashboard-test-token-with-more-than-32-characters"


def make_bars() -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    result: list[MarketBar] = []
    for index in range(5):
        close = Decimal(100 + index)
        result.append(
            MarketBar(
                instrument_id="TEST-EQUITY",
                asset_class=AssetClass.EQUITY,
                venue="TEST_EXCHANGE",
                timestamp=start + timedelta(days=index),
                timeframe="1d",
                open=close,
                high=close * Decimal("1.01"),
                low=close * Decimal("0.99"),
                close=close,
                volume=Decimal("1000"),
                volume_unit="shares",
                currency="USD",
                volume_type=VolumeType.TRADED,
                source="api_test_fixture",
                adjustment="unadjusted",
            )
        )
    return result


def add_dataset(root, name: str = "raw/equity.csv", *, with_manifest: bool = True):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    bars = make_bars()
    write_bars(path, bars)
    if with_manifest:
        create_dataset_manifest(
            path,
            bars,
            provider="test_provider",
            endpoint="local_file",
            corporate_action_coverage="not_assessed",
        )
    return path


def test_inventory_lists_nested_csv_and_does_not_claim_verification(tmp_path):
    add_dataset(tmp_path)
    payload = build_dataset_inventory(tmp_path)

    assert payload["dataset_root_available"] is True
    assert payload["total_count"] == 1
    assert payload["truncated"] is False
    dataset = payload["datasets"][0]
    assert dataset["relative_path"] == "raw/equity.csv"
    assert dataset["manifest_status"] == "present_unverified"
    assert dataset["manifest"]["instrument_id"] == "TEST-EQUITY"
    assert dataset["manifest"]["data_rights_status"] == "unverified"


def test_detail_verifies_manifest_and_atlas_schema(tmp_path):
    path = add_dataset(tmp_path)
    inventory = build_dataset_inventory(tmp_path)
    dataset_id = inventory["datasets"][0]["id"]

    detail = build_dataset_detail(tmp_path, dataset_id)

    assert detail is not None
    assert detail["validation"]["status"] == "valid"
    assert detail["validation"]["row_count"] == 5
    assert detail["provenance_status"] == "verified"
    assert detail["manifest"]["sha256"]
    assert "does not authenticate the provider" in detail["verification_scope"]


def test_detail_distinguishes_valid_data_from_missing_provenance(tmp_path):
    add_dataset(tmp_path, with_manifest=False)
    dataset_id = build_dataset_inventory(tmp_path)["datasets"][0]["id"]

    detail = build_dataset_detail(tmp_path, dataset_id)

    assert detail is not None
    assert detail["validation"]["status"] == "valid"
    assert detail["provenance_status"] == "missing"


def test_detail_reports_checksum_mismatch_without_leaking_local_path(tmp_path):
    path = add_dataset(tmp_path)
    path.write_text(
        path.read_text(encoding="utf-8").replace("api_test_fixture", "tampered_source"),
        encoding="utf-8",
    )
    dataset_id = build_dataset_inventory(tmp_path)["datasets"][0]["id"]

    detail = build_dataset_detail(tmp_path, dataset_id)

    assert detail is not None
    assert detail["validation"]["status"] == "valid"
    assert detail["provenance_status"] == "failed"
    assert detail["provenance_error"] == "The CSV checksum does not match the manifest."
    assert str(tmp_path) not in json.dumps(detail)


def test_inventory_skips_symlinked_csv_files(tmp_path):
    outside = tmp_path.parent / "outside.csv"
    add_dataset(tmp_path, name="inside.csv", with_manifest=False)
    outside.write_text("not a dataset", encoding="utf-8")
    (tmp_path / "linked.csv").symlink_to(outside)

    payload = build_dataset_inventory(tmp_path)

    assert payload["total_count"] == 1
    assert [entry["file_name"] for entry in payload["datasets"]] == ["inside.csv"]


def test_invalid_dataset_id_and_unavailable_root_return_not_found(tmp_path):
    assert build_dataset_detail(tmp_path / "missing", "a" * 24) is None
    assert build_dataset_detail(tmp_path, "../outside") is None


def test_api_requires_bearer_token_and_only_allows_read_methods(tmp_path):
    add_dataset(tmp_path)
    server = create_server(tmp_path, TOKEN, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        connection = http.client.HTTPConnection(host, port, timeout=3)
        connection.request("GET", "/api/v1/datasets")
        unauthorized = connection.getresponse()
        assert unauthorized.status == 401
        unauthorized.read()

        connection.request(
            "GET",
            "/api/v1/datasets",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        authorized = connection.getresponse()
        payload = json.loads(authorized.read())
        assert authorized.status == 200
        assert payload["total_count"] == 1

        connection.request(
            "POST",
            "/api/v1/datasets",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        forbidden = connection.getresponse()
        assert forbidden.status == 405
        forbidden.read()
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_api_refuses_remote_bind_and_short_tokens(tmp_path):
    try:
        create_server(tmp_path, TOKEN, host="0.0.0.0", port=0)
    except ValueError as exc:
        assert "loopback" in str(exc)
    else:
        raise AssertionError("remote bind must be refused")

    try:
        create_server(tmp_path, "short", port=0)
    except ValueError as exc:
        assert "32 characters" in str(exc)
    else:
        raise AssertionError("short API tokens must be refused")
