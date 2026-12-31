from __future__ import annotations

from hashlib import sha256
import shutil
import sqlite3
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile
from io import BytesIO

import pytest
from sqlalchemy import create_engine, select

from atlas_quant.api.models import AgentWorkspaceState, Base
from atlas_quant.api.workspace_state import WorkspaceStateStore


@pytest.fixture
def workspace_state_store(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'workspace-state.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    root = tmp_path / "worker-files"
    root.mkdir()
    yield engine, root, WorkspaceStateStore(engine, root)
    engine.dispose()


def test_workspace_snapshot_restores_manifest_runs_and_sqlite_ledger(workspace_state_store):
    engine, root, store = workspace_state_store
    workspace_id = uuid4()
    workspace_dir = root / str(workspace_id)
    ledger_path = workspace_dir / "state" / "paper-ledger.sqlite3"

    with store.guard(workspace_id, uuid4()):
        (workspace_dir / "workspace.json").write_text(
            '{"datasets":{"btc":"datasets/btc.csv"}}',
            encoding="utf-8",
        )
        dataset_path = workspace_dir / "datasets" / "btc.csv"
        dataset_path.parent.mkdir(parents=True)
        dataset_path.write_text("timestamp,close\n2026-01-01T00:00:00Z,100\n", encoding="utf-8")
        run_path = workspace_dir / "state" / "runs" / "baseline.json"
        run_path.parent.mkdir(parents=True)
        run_path.write_text('{"run_id":"baseline-1"}', encoding="utf-8")
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(ledger_path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE ledger_check (value TEXT NOT NULL)")
            db.execute("INSERT INTO ledger_check(value) VALUES ('committed-paper-state')")

    with engine.connect() as connection:
        stored = connection.execute(
            select(
                AgentWorkspaceState.archive_size,
                AgentWorkspaceState.archive_data,
                AgentWorkspaceState.archive_sha256,
            ).where(AgentWorkspaceState.workspace_id == workspace_id)
        ).one()
        assert stored.archive_size == len(stored.archive_data)
        assert stored.archive_sha256 == sha256(stored.archive_data).hexdigest()

    shutil.rmtree(workspace_dir)
    with store.guard(workspace_id, uuid4()):
        assert (workspace_dir / "workspace.json").is_file()
        assert (workspace_dir / "datasets" / "btc.csv").read_text(encoding="utf-8").startswith(
            "timestamp,close"
        )
        assert (workspace_dir / "state" / "runs" / "baseline.json").read_text(
            encoding="utf-8"
        ) == '{"run_id":"baseline-1"}'
        with sqlite3.connect(ledger_path) as db:
            value = db.execute("SELECT value FROM ledger_check").fetchone()[0]
        assert value == "committed-paper-state"


def test_workspace_snapshot_rejects_corrupted_archive_before_restore(workspace_state_store):
    engine, root, store = workspace_state_store
    workspace_id = uuid4()
    workspace_dir = root / str(workspace_id)

    with store.guard(workspace_id, uuid4()):
        (workspace_dir / "workspace.json").write_text(
            '{"datasets":{"btc":"datasets/btc.csv"}}',
            encoding="utf-8",
        )

    with engine.begin() as connection:
        connection.execute(
            AgentWorkspaceState.__table__.update()
            .where(AgentWorkspaceState.workspace_id == workspace_id)
            .values(
                archive_data=b"not-a-valid-snapshot",
                archive_size=len(b"not-a-valid-snapshot"),
            )
        )

    shutil.rmtree(workspace_dir)
    with pytest.raises(ValueError, match="integrity check"):
        with store.guard(workspace_id, uuid4()):
            pytest.fail("corrupt snapshot must not be exposed to the runtime")
    assert not workspace_dir.exists()


def test_workspace_snapshot_rejects_zip_path_traversal(workspace_state_store):
    engine, root, store = workspace_state_store
    workspace_id = uuid4()
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("../outside.txt", "must not escape workspace")
        archive.writestr("workspace.json", '{"datasets":{"btc":"data.csv"}}')
    archive_data = buffer.getvalue()

    with engine.begin() as connection:
        connection.execute(
            AgentWorkspaceState.__table__.insert().values(
                workspace_id=workspace_id,
                archive_data=archive_data,
                archive_sha256=sha256(archive_data).hexdigest(),
                archive_size=len(archive_data),
            )
        )

    with pytest.raises(ValueError, match="unsafe path"):
        with store.guard(workspace_id, uuid4()):
            pytest.fail("unsafe archive must not be extracted")
    assert not (root / "outside.txt").exists()


def test_workspace_lease_prevents_concurrent_owner_and_releases(workspace_state_store):
    _, _, store = workspace_state_store
    workspace_id = uuid4()
    first_token = uuid4()
    second_token = uuid4()

    assert store._try_acquire_lease(workspace_id, first_token) is True
    assert store._try_acquire_lease(workspace_id, second_token) is False
    assert store._renew_lease(workspace_id, first_token) is True

    store._release_lease(workspace_id, first_token)
    assert store._try_acquire_lease(workspace_id, second_token) is True
    store._release_lease(workspace_id, second_token)


def test_stale_workspace_lease_cannot_overwrite_newer_snapshot(workspace_state_store):
    _, root, store = workspace_state_store
    workspace_id = uuid4()
    first_token = uuid4()
    second_token = uuid4()
    workspace_dir = root / str(workspace_id)
    workspace_dir.mkdir()

    assert store._try_acquire_lease(workspace_id, first_token) is True
    (workspace_dir / "state.json").write_text('{"owner":"first"}', encoding="utf-8")
    store._release_lease(workspace_id, first_token)

    assert store._try_acquire_lease(workspace_id, second_token) is True
    (workspace_dir / "state.json").write_text('{"owner":"second"}', encoding="utf-8")

    with pytest.raises(RuntimeError, match="lease was lost"):
        store._persist(workspace_id, first_token)

    store._persist(workspace_id, second_token)
    store._release_lease(workspace_id, second_token)
    shutil.rmtree(workspace_dir)
    store._restore(workspace_id)

    assert (workspace_dir / "state.json").read_text(encoding="utf-8") == '{"owner":"second"}'
