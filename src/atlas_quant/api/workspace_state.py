"""Durable, workspace-scoped snapshots for ephemeral agent worker filesystems."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
from tempfile import mkdtemp
from threading import Event, Thread
import time
from uuid import UUID
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from sqlalchemy import Engine, delete, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from atlas_quant.api.models import AgentWorkspaceLock, AgentWorkspaceState

_MAX_ARCHIVE_BYTES = 25_000_000
_MAX_EXPANDED_BYTES = 100_000_000
_MAX_FILES = 2_048
_CHUNK_BYTES = 1024 * 1024


class WorkspaceStateStore:
    """Serialize workspace state through short Neon transactions and renewable leases.

    The daemon's local directory is only a working copy. A database-backed lease
    coordinates overlapping daemons without session-level features, so the store
    works with Neon's transaction-mode pooler as well as direct connections.
    """

    def __init__(
        self,
        engine: Engine,
        workspace_root: str | Path,
        *,
        lease_seconds: float = 90.0,
        heartbeat_interval_seconds: float = 30.0,
        lock_wait_timeout_seconds: float = 300.0,
    ) -> None:
        root = Path(workspace_root).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError("workspace_root must be an existing directory")
        if engine.dialect.name not in {"postgresql", "sqlite"}:
            raise ValueError("workspace snapshots require PostgreSQL or SQLite")
        if not 30 <= lease_seconds <= 900:
            raise ValueError("lease_seconds must be between 30 and 900")
        if not 1 <= heartbeat_interval_seconds < lease_seconds / 2:
            raise ValueError("heartbeat interval must be positive and less than half the lease")
        if not 1 <= lock_wait_timeout_seconds <= 3600:
            raise ValueError("lock wait timeout must be between 1 and 3600 seconds")
        self._engine = engine
        self._root = root
        self._lease_seconds = lease_seconds
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._lock_wait_timeout_seconds = lock_wait_timeout_seconds

    @contextmanager
    def guard(self, workspace_id: UUID, lease_token: UUID) -> Iterator[None]:
        if not isinstance(workspace_id, UUID) or not isinstance(lease_token, UUID):
            raise TypeError("workspace_id and lease_token must be UUIDs")

        deadline = time.monotonic() + self._lock_wait_timeout_seconds
        while not self._try_acquire_lease(workspace_id, lease_token):
            if time.monotonic() >= deadline:
                raise TimeoutError("workspace is busy and its lease could not be acquired")
            time.sleep(0.25)

        stop_heartbeat = Event()
        lease_lost = Event()

        def renew_until_stopped() -> None:
            while not stop_heartbeat.wait(self._heartbeat_interval_seconds):
                try:
                    if not self._renew_lease(workspace_id, lease_token):
                        lease_lost.set()
                        return
                except Exception:
                    lease_lost.set()
                    return

        heartbeat = Thread(
            target=renew_until_stopped,
            name=f"atlas-workspace-lease-{workspace_id.hex[:8]}",
            daemon=True,
        )
        heartbeat.start()
        try:
            self._restore(workspace_id)
            if lease_lost.is_set() or not self._renew_lease(workspace_id, lease_token):
                lease_lost.set()
                raise RuntimeError("agent workspace lease was lost before agent execution")
            yield
            if lease_lost.is_set() or not self._renew_lease(workspace_id, lease_token):
                lease_lost.set()
                raise RuntimeError("agent workspace lease was lost before snapshot persistence")
            self._persist(workspace_id, lease_token)
        finally:
            stop_heartbeat.set()
            heartbeat.join(timeout=self._heartbeat_interval_seconds + 1)
            self._release_lease(workspace_id, lease_token)

    def _try_acquire_lease(self, workspace_id: UUID, lease_token: UUID) -> bool:
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self._lease_seconds)
        table = AgentWorkspaceLock.__table__
        if self._engine.dialect.name == "postgresql":
            insert_statement = postgresql_insert(table).values(
                workspace_id=workspace_id,
                lease_token=lease_token,
                lease_expires_at=expires_at,
                updated_at=now,
            )
        else:
            insert_statement = sqlite_insert(table).values(
                workspace_id=workspace_id,
                lease_token=lease_token,
                lease_expires_at=expires_at,
                updated_at=now,
            )
        statement = insert_statement.on_conflict_do_update(
            index_elements=[table.c.workspace_id],
            set_={
                "lease_token": insert_statement.excluded.lease_token,
                "lease_expires_at": insert_statement.excluded.lease_expires_at,
                "updated_at": now,
            },
            where=or_(
                table.c.lease_expires_at <= now,
                table.c.lease_token == lease_token,
            ),
        ).returning(table.c.lease_token)
        with self._engine.begin() as connection:
            acquired = connection.execute(statement).scalar_one_or_none()
        return acquired == lease_token

    def _renew_lease(self, workspace_id: UUID, lease_token: UUID) -> bool:
        now = datetime.now(UTC)
        table = AgentWorkspaceLock.__table__
        statement = (
            update(table)
            .where(
                table.c.workspace_id == workspace_id,
                table.c.lease_token == lease_token,
                table.c.lease_expires_at > now,
            )
            .values(
                lease_expires_at=now + timedelta(seconds=self._lease_seconds),
                updated_at=now,
            )
            .returning(table.c.lease_token)
        )
        with self._engine.begin() as connection:
            renewed = connection.execute(statement).scalar_one_or_none()
        return renewed == lease_token

    def _release_lease(self, workspace_id: UUID, lease_token: UUID) -> None:
        table = AgentWorkspaceLock.__table__
        statement = delete(table).where(
            table.c.workspace_id == workspace_id,
            table.c.lease_token == lease_token,
        )
        with self._engine.begin() as connection:
            connection.execute(statement)

    def _workspace_dir(self, workspace_id: UUID) -> Path:
        candidate = self._root / str(workspace_id)
        if candidate.is_symlink():
            raise ValueError("agent workspace directory must not be a symlink")
        try:
            resolved = candidate.resolve(strict=False)
            resolved.relative_to(self._root)
        except (OSError, RuntimeError, ValueError):
            raise ValueError("agent workspace directory is outside its configured root") from None
        if resolved != candidate:
            raise ValueError("agent workspace directory path is not canonical")
        return candidate

    def _clear_workspace(self, workspace_dir: Path) -> None:
        if workspace_dir.is_symlink():
            raise ValueError("agent workspace directory must not be a symlink")
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir)
        workspace_dir.mkdir(mode=0o700, parents=False, exist_ok=True)

    def _restore(self, workspace_id: UUID) -> None:
        workspace_dir = self._workspace_dir(workspace_id)
        query = select(
            AgentWorkspaceState.archive_data,
            AgentWorkspaceState.archive_sha256,
            AgentWorkspaceState.archive_size,
        ).where(AgentWorkspaceState.workspace_id == workspace_id)
        with self._engine.connect() as connection:
            row = connection.execute(query).one_or_none()

        if row is None:
            self._clear_workspace(workspace_dir)
            return

        archive_data, expected_hash, expected_size = row
        if (
            not isinstance(archive_data, (bytes, bytearray))
            or len(archive_data) != expected_size
            or not 1 <= expected_size <= _MAX_ARCHIVE_BYTES
            or not isinstance(expected_hash, str)
            or sha256(archive_data).hexdigest() != expected_hash
        ):
            raise ValueError("saved workspace snapshot failed its integrity check")

        staging_dir = Path(
            mkdtemp(prefix=f".atlas-restore-{workspace_id.hex}-", dir=self._root)
        )
        try:
            self._extract_archive(bytes(archive_data), staging_dir)
            if workspace_dir.is_symlink():
                raise ValueError("agent workspace directory must not be a symlink")
            if workspace_dir.exists():
                shutil.rmtree(workspace_dir)
            os.replace(staging_dir, workspace_dir)
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir)

    def _extract_archive(self, archive_data: bytes, destination: Path) -> None:
        expanded_bytes = 0
        try:
            with ZipFile(BytesIO(archive_data), "r") as archive:
                entries = archive.infolist()
                if not entries or len(entries) > _MAX_FILES:
                    raise ValueError("saved workspace snapshot has an invalid file count")
                for info in entries:
                    name = PurePosixPath(info.filename)
                    if (
                        not info.filename
                        or "\\" in info.filename
                        or name.is_absolute()
                        or any(part in {"", ".", ".."} for part in name.parts)
                    ):
                        raise ValueError("saved workspace snapshot contains an unsafe path")
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK or mode not in {0, stat.S_IFREG, stat.S_IFDIR}:
                        raise ValueError("saved workspace snapshot contains a non-regular file")
                    expanded_bytes += info.file_size
                    if expanded_bytes > _MAX_EXPANDED_BYTES:
                        raise ValueError("saved workspace snapshot expands beyond its size limit")
                    target = destination.joinpath(*name.parts)
                    target.resolve(strict=False).relative_to(destination)
                    if info.is_dir():
                        target.mkdir(mode=0o700, parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    written = 0
                    with archive.open(info, "r") as source, target.open("xb") as output:
                        while chunk := source.read(_CHUNK_BYTES):
                            written += len(chunk)
                            if written > info.file_size or written > _MAX_EXPANDED_BYTES:
                                raise ValueError("saved workspace file exceeded its declared size")
                            output.write(chunk)
                    if written != info.file_size:
                        raise ValueError("saved workspace file was truncated")
        except BadZipFile as exc:
            raise ValueError("saved workspace snapshot is not a valid archive") from exc

    def _checkpoint_sqlite_files(self, workspace_dir: Path) -> None:
        for database_path in workspace_dir.rglob("*"):
            if database_path.is_symlink():
                raise ValueError("agent workspace must not contain symlinks")
            if not database_path.is_file() or database_path.suffix.casefold() not in {
                ".sqlite",
                ".sqlite3",
                ".db",
            }:
                continue
            connection = sqlite3.connect(str(database_path), timeout=15.0)
            try:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                connection.close()
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{database_path}{suffix}")
                if sidecar.exists():
                    if sidecar.is_symlink():
                        raise ValueError("agent workspace database sidecar must not be a symlink")
                    sidecar.unlink()

    def _build_archive(self, workspace_dir: Path) -> bytes:
        if workspace_dir.is_symlink() or not workspace_dir.is_dir():
            raise ValueError("agent workspace directory is missing or unsafe")
        self._checkpoint_sqlite_files(workspace_dir)

        buffer = BytesIO()
        file_count = 0
        expanded_bytes = 0
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
            for path in sorted(workspace_dir.rglob("*")):
                if path.is_symlink():
                    raise ValueError("agent workspace must not contain symlinks")
                if not path.is_file():
                    continue
                relative = path.relative_to(workspace_dir).as_posix()
                if relative.startswith("/") or ".." in PurePosixPath(relative).parts:
                    raise ValueError("agent workspace contains an unsafe path")
                if path.suffix.casefold() in {".tmp", ".part"}:
                    continue
                file_count += 1
                expanded_bytes += path.stat().st_size
                if file_count > _MAX_FILES or expanded_bytes > _MAX_EXPANDED_BYTES:
                    raise ValueError("agent workspace exceeds the snapshot file or size limit")
                archive.write(path, arcname=relative)
                if buffer.tell() > _MAX_ARCHIVE_BYTES:
                    raise ValueError("agent workspace snapshot exceeds the 25 MB storage limit")
        data = buffer.getvalue()
        if not data or len(data) > _MAX_ARCHIVE_BYTES:
            raise ValueError("agent workspace snapshot is empty or exceeds its storage limit")
        return data

    def _persist(self, workspace_id: UUID, lease_token: UUID) -> None:
        workspace_dir = self._workspace_dir(workspace_id)
        archive_data = self._build_archive(workspace_dir)
        values = {
            "workspace_id": workspace_id,
            "archive_data": archive_data,
            "archive_sha256": sha256(archive_data).hexdigest(),
            "archive_size": len(archive_data),
        }
        table = AgentWorkspaceState.__table__
        if self._engine.dialect.name == "postgresql":
            statement = postgresql_insert(table).values(**values)
        else:
            statement = sqlite_insert(table).values(**values)
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.workspace_id],
            set_={
                "archive_data": statement.excluded.archive_data,
                "archive_sha256": statement.excluded.archive_sha256,
                "archive_size": statement.excluded.archive_size,
                "updated_at": text("CURRENT_TIMESTAMP"),
            },
        )
        lock_table = AgentWorkspaceLock.__table__
        with self._engine.begin() as connection:
            current_lease = connection.execute(
                select(
                    lock_table.c.lease_token,
                    lock_table.c.lease_expires_at,
                )
                .where(
                    lock_table.c.workspace_id == workspace_id,
                    lock_table.c.lease_token == lease_token,
                    lock_table.c.lease_expires_at > datetime.now(UTC),
                )
                .with_for_update()
            ).one_or_none()
            if current_lease is None:
                raise RuntimeError("workspace lease was lost before committing its snapshot")
            connection.execute(statement)


def build_workspace_state_context_factory(
    engine: Engine,
) -> Callable[[UUID, UUID], AbstractContextManager[None]]:
    """Create a per-workspace guard factory from the worker's configured root."""
    raw_root = os.environ.get("ATLAS_AGENT_WORKSPACE_ROOT", "").strip()
    if not raw_root:
        raise ValueError("ATLAS_AGENT_WORKSPACE_ROOT must be configured")
    try:
        workspace_root = Path(raw_root).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("ATLAS_AGENT_WORKSPACE_ROOT must be an existing directory") from None
    store = WorkspaceStateStore(engine, workspace_root)
    return store.guard
