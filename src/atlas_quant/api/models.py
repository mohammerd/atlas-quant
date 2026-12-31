"""Persistence models for users, identities, workspaces and agent sessions."""
from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Shared metadata for application tables and Alembic migrations."""


class WorkspaceRole(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    RESEARCHER = "researcher"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    identities: Mapped[list[UserIdentity]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    memberships: Mapped[list[WorkspaceMembership]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class UserIdentity(Base):
    """Maps a verified identity-provider subject to one internal Atlas user."""

    __tablename__ = "user_identities"
    __table_args__ = (
        UniqueConstraint("provider", "subject", name="uq_user_identities_provider_subject"),
        Index("ix_user_identities_user_id", "user_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(160), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="identities")


class Workspace(Base):
    __tablename__ = "workspaces"
    __table_args__ = (
        CheckConstraint("length(name) > 0", name="ck_workspaces_name_nonempty"),
        Index("ix_workspaces_created_by_user_id", "created_by_user_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_by_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    created_by: Mapped[User] = relationship()
    memberships: Mapped[list[WorkspaceMembership]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )


class WorkspaceMembership(Base):
    __tablename__ = "workspace_memberships"
    __table_args__ = (
        CheckConstraint(
            "role IN ('owner', 'admin', 'researcher', 'reviewer', 'viewer')",
            name="ck_workspace_memberships_role",
        ),
        Index("ix_workspace_memberships_workspace_id", "workspace_id"),
        Index("ix_workspace_memberships_user_active", "user_id", "revoked_at"),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="memberships")
    workspace: Mapped[Workspace] = relationship(back_populates="memberships")


class AgentSession(Base):
    """Durable conversation container owned by exactly one workspace."""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        CheckConstraint(
            "role IN ('scout', 'quant', 'research', 'trader', 'portfolio', 'audit')",
            name="ck_agent_sessions_role",
        ),
        CheckConstraint("status IN ('active', 'archived')", name="ck_agent_sessions_status"),
        CheckConstraint("length(title) BETWEEN 1 AND 120", name="ck_agent_sessions_title"),
        UniqueConstraint("id", "workspace_id", name="uq_agent_sessions_id_workspace"),
        Index("ix_agent_sessions_workspace_updated", "workspace_id", "updated_at"),
        Index("ix_agent_sessions_creator", "created_by_user_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    created_by_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AgentJob(Base):
    """Durable, workspace-owned request for one bounded agent execution."""

    __tablename__ = "agent_jobs"
    __table_args__ = (
        CheckConstraint(
            "role IN ('scout', 'quant', 'research', 'trader', 'portfolio', 'audit')",
            name="ck_agent_jobs_role",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_agent_jobs_status",
        ),
        CheckConstraint("attempts >= 0 AND max_attempts = 1", name="ck_agent_jobs_attempts"),
        CheckConstraint("length(task) BETWEEN 1 AND 10000", name="ck_agent_jobs_task"),
        ForeignKeyConstraint(
            ["session_id", "workspace_id"],
            ["agent_sessions.id", "agent_sessions.workspace_id"],
            ondelete="CASCADE",
            name="fk_agent_jobs_session_workspace",
        ),
        Index("ix_agent_jobs_queue", "status", "created_at", "id"),
        Index("ix_agent_jobs_workspace_created", "workspace_id", "created_at"),
        Index("ix_agent_jobs_session_created", "session_id", "created_at"),
        Index("ix_agent_jobs_lease", "status", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    requested_by_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    task: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AgentMessage(Base):
    """A user message or final assistant response; never a hidden reasoning trace."""

    __tablename__ = "agent_messages"
    __table_args__ = (
        CheckConstraint(
            "speaker IN ('user', 'assistant')", name="ck_agent_messages_speaker"
        ),
        CheckConstraint(
            "length(content) BETWEEN 1 AND 20000", name="ck_agent_messages_content"
        ),
        ForeignKeyConstraint(
            ["session_id", "workspace_id"],
            ["agent_sessions.id", "agent_sessions.workspace_id"],
            ondelete="CASCADE",
            name="fk_agent_messages_session_workspace",
        ),
        UniqueConstraint(
            "session_id", "sequence_number", name="uq_agent_messages_session_sequence"
        ),
        Index("ix_agent_messages_session_created", "session_id", "created_at", "id"),
        Index("ix_agent_messages_session_sequence", "session_id", "sequence_number"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    speaker: Mapped[str] = mapped_column(String(16), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )




class StoredExchangeConnection(Base):
    """Encrypted, workspace-owned read-only exchange account credentials."""

    __tablename__ = "exchange_connections"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "exchange",
            "credential_fingerprint",
            name="uq_exchange_connections_workspace_credential",
        ),
        CheckConstraint(
            "exchange IN ('binance_spot', 'bitget_uta')",
            name="ck_exchange_connections_exchange",
        ),
        CheckConstraint(
            "status IN ('connected', 'revoked', 'permission_changed')",
            name="ck_exchange_connections_status",
        ),
        CheckConstraint("length(label) BETWEEN 1 AND 80", name="ck_exchange_connections_label"),
        CheckConstraint("length(credential_fingerprint) = 64", name="ck_exchange_connections_fingerprint"),
        Index("ix_exchange_connections_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    created_by_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    exchange: Mapped[str] = mapped_column(String(24), nullable=False)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    api_key_hint: Mapped[str] = mapped_column(String(8), nullable=False)
    credential_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    credential_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    permission_summary: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="connected")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class StoredExchangeAccountSnapshot(Base):
    """Append-only normalized account snapshot captured from a connected exchange."""

    __tablename__ = "exchange_account_snapshots"
    __table_args__ = (
        CheckConstraint(
            "exchange IN ('binance_spot', 'bitget_uta')",
            name="ck_exchange_account_snapshots_exchange",
        ),
        CheckConstraint(
            "length(content_hash) = 64",
            name="ck_exchange_account_snapshots_content_hash",
        ),
        Index(
            "ix_exchange_account_snapshots_workspace_connection_time",
            "workspace_id",
            "connection_id",
            "captured_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("exchange_connections.id", ondelete="CASCADE"),
        nullable=False,
    )
    exchange: Mapped[str] = mapped_column(String(24), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StoredDailyAccountBaseline(Base):
    """Immutable, credential-bound UTC-day equity baseline backed by one account snapshot."""

    __tablename__ = "daily_account_baselines"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "utc_date",
            name="uq_daily_account_baselines_connection_day",
        ),
        CheckConstraint(
            "exchange = 'binance_spot'",
            name="ck_daily_account_baselines_exchange",
        ),
        CheckConstraint(
            "environment = 'testnet'",
            name="ck_daily_account_baselines_environment",
        ),
        CheckConstraint(
            "length(credential_fingerprint) = 64",
            name="ck_daily_account_baselines_credential_fingerprint",
        ),
        CheckConstraint(
            "length(source_snapshot_hash) = 64",
            name="ck_daily_account_baselines_source_snapshot_hash",
        ),
        CheckConstraint(
            "length(content_hash) = 64",
            name="ck_daily_account_baselines_content_hash",
        ),
        Index(
            "ix_daily_account_baselines_workspace_connection_day",
            "workspace_id",
            "connection_id",
            "utc_date",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("exchange_connections.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_snapshot_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("exchange_account_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    exchange: Mapped[str] = mapped_column(String(24), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    utc_date: Mapped[date] = mapped_column(Date, nullable=False)
    baseline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    credential_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    quote_currency: Mapped[str] = mapped_column(String(12), nullable=False)
    total_equity: Mapped[str] = mapped_column(String(80), nullable=False)
    gross_exposure: Mapped[str] = mapped_column(String(80), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StoredExecutionSession(Base):
    """Credential-bound sandbox execution session with immutable opening equity."""

    __tablename__ = "execution_sessions"
    __table_args__ = (
        CheckConstraint(
            "exchange = 'binance_spot'",
            name="ck_execution_sessions_exchange",
        ),
        CheckConstraint(
            "environment = 'testnet'",
            name="ck_execution_sessions_environment",
        ),
        CheckConstraint(
            "status IN ('active', 'closed', 'invalidated')",
            name="ck_execution_sessions_status",
        ),
        CheckConstraint(
            "length(credential_fingerprint) = 64",
            name="ck_execution_sessions_credential_fingerprint",
        ),
        CheckConstraint(
            "length(baseline_snapshot_hash) = 64",
            name="ck_execution_sessions_baseline_snapshot_hash",
        ),
        Index(
            "ix_execution_sessions_workspace_connection_started",
            "workspace_id",
            "connection_id",
            "started_at",
        ),
        Index(
            "uq_execution_sessions_one_active_per_connection",
            "connection_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exchange_connections.id", ondelete="CASCADE"), nullable=False
    )
    baseline_snapshot_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("exchange_account_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    )
    exchange: Mapped[str] = mapped_column(String(24), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    credential_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    quote_currency: Mapped[str] = mapped_column(String(12), nullable=False)
    baseline_equity: Mapped[str] = mapped_column(String(80), nullable=False)
    peak_equity: Mapped[str] = mapped_column(String(80), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class StoredExecutionOrder(Base):
    """Workspace-scoped live Spot order lifecycle record."""

    __tablename__ = "execution_orders"
    __table_args__ = (
        UniqueConstraint("workspace_id", "intent_id", name="uq_execution_orders_workspace_intent"),
        UniqueConstraint("order_id", "workspace_id", name="uq_execution_orders_id_workspace"),
        CheckConstraint(
            "state IN ('awaiting_approval', 'blocked', 'approved', 'submitting', 'unknown', "
            "'submitted', 'partially_filled', 'filled', 'cancelled', 'rejected')",
            name="ck_execution_orders_state",
        ),
        CheckConstraint("length(fingerprint) = 64", name="ck_execution_orders_fingerprint"),
        Index("ix_execution_orders_workspace_created", "workspace_id", "created_at"),
        Index("ix_execution_orders_workspace_state", "workspace_id", "state"),
        CheckConstraint(
            "account_credential_fingerprint IS NULL OR length(account_credential_fingerprint) = 64",
            name="ck_execution_orders_account_credential_fingerprint",
        ),
    )

    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    intent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    client_order_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    request_json: Mapped[str] = mapped_column(Text, nullable=False)
    pretrade_json: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approval_actor_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    venue_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    receipt_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_connection_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    account_credential_fingerprint: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )


class StoredExecutionEvent(Base):
    """Append-only hash-chained event for one live execution order."""

    __tablename__ = "execution_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["order_id", "workspace_id"],
            ["execution_orders.order_id", "execution_orders.workspace_id"],
            ondelete="CASCADE",
            name="fk_execution_events_order_workspace",
        ),
        UniqueConstraint("order_id", "sequence_number", name="uq_execution_events_sequence"),
        CheckConstraint("sequence_number >= 1", name="ck_execution_events_sequence"),
        CheckConstraint("length(previous_hash) = 64", name="ck_execution_events_previous_hash"),
        CheckConstraint("length(event_hash) = 64", name="ck_execution_events_hash"),
        Index("ix_execution_events_workspace_time", "workspace_id", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class StoredExecutionFill(Base):
    """One idempotently persisted provider fill and its fee details."""

    __tablename__ = "execution_fills"
    __table_args__ = (
        ForeignKeyConstraint(
            ["order_id", "workspace_id"],
            ["execution_orders.order_id", "execution_orders.workspace_id"],
            ondelete="CASCADE",
            name="fk_execution_fills_order_workspace",
        ),
        UniqueConstraint(
            "order_id", "provider", "provider_fill_id",
            name="uq_execution_fills_provider_fill",
        ),
        CheckConstraint(
            "provider IN ('binance_spot', 'bitget_uta')",
            name="ck_execution_fills_provider",
        ),
        CheckConstraint(
            "length(content_hash) = 64",
            name="ck_execution_fills_content_hash",
        ),
        Index("ix_execution_fills_workspace_order_time", "workspace_id", "order_id", "executed_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_fill_id: Mapped[str] = mapped_column(String(128), nullable=False)
    venue_order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    client_order_id: Mapped[str] = mapped_column(String(36), nullable=False)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[str] = mapped_column(String(80), nullable=False)
    price: Mapped[str] = mapped_column(String(80), nullable=False)
    fees: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StoredExecutionHalt(Base):
    """Current workspace emergency-stop state."""

    __tablename__ = "execution_halts"

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    halted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StoredExecutionHaltEvent(Base):
    """Append-only hash-chained history of workspace halt/resume operations."""

    __tablename__ = "execution_halt_events"
    __table_args__ = (
        UniqueConstraint("workspace_id", "sequence_number", name="uq_execution_halt_events_sequence"),
        CheckConstraint("sequence_number >= 1", name="ck_execution_halt_events_sequence"),
        CheckConstraint("length(previous_hash) = 64", name="ck_execution_halt_events_previous_hash"),
        CheckConstraint("length(event_hash) = 64", name="ck_execution_halt_events_hash"),
        Index("ix_execution_halt_events_workspace_time", "workspace_id", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    halted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class StoredTradingMandate(Base):
    """Immutable, workspace-owned human-approved mandate terms and revocation state."""

    __tablename__ = "trading_mandates"
    __table_args__ = (
        UniqueConstraint("id", "workspace_id", name="uq_trading_mandates_id_workspace"),
        UniqueConstraint("workspace_id", "mandate_id", name="uq_trading_mandates_workspace_mandate"),
        CheckConstraint("length(mandate_id) BETWEEN 1 AND 128", name="ck_trading_mandates_id"),
        CheckConstraint("length(fingerprint) = 64", name="ck_trading_mandates_fingerprint"),
        CheckConstraint(
            "(revoked_at IS NULL AND revoked_by_user_id IS NULL AND revocation_reason IS NULL) "
            "OR (revoked_at IS NOT NULL AND revoked_by_user_id IS NOT NULL "
            "AND revocation_reason IS NOT NULL)",
            name="ck_trading_mandates_revocation_consistent",
        ),
        Index("ix_trading_mandates_workspace_created", "workspace_id", "created_at"),
        Index("ix_trading_mandates_workspace_revoked", "workspace_id", "revoked_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    mandate_id: Mapped[str] = mapped_column(String(128), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    terms_json: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    approved_by_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TradingMandateEvent(Base):
    """Hash-chained approval/revocation evidence for one stored mandate."""

    __tablename__ = "trading_mandate_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["mandate_record_id", "workspace_id"],
            ["trading_mandates.id", "trading_mandates.workspace_id"],
            ondelete="CASCADE",
            name="fk_trading_mandate_events_mandate_workspace",
        ),
        UniqueConstraint(
            "mandate_record_id", "sequence_number",
            name="uq_trading_mandate_events_sequence",
        ),
        CheckConstraint(
            "event_type IN ('approved', 'revoked')",
            name="ck_trading_mandate_events_type",
        ),
        CheckConstraint("sequence_number >= 1", name="ck_trading_mandate_events_sequence"),
        CheckConstraint("length(previous_hash) = 64", name="ck_trading_mandate_events_previous_hash"),
        CheckConstraint("length(event_hash) = 64", name="ck_trading_mandate_events_hash"),
        Index("ix_trading_mandate_events_workspace_time", "workspace_id", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    mandate_record_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)

class AgentWorkspaceLock(Base):
    """Short-lived workspace lease shared by workers using pooled database connections."""

    __tablename__ = "agent_workspace_locks"

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        primary_key=True,
    )
    lease_token: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AgentWorkspaceState(Base):
    """Compressed workspace files persisted across daemon instances and deployments."""

    __tablename__ = "agent_workspace_states"
    __table_args__ = (
        CheckConstraint(
            "archive_size BETWEEN 1 AND 25000000",
            name="ck_agent_workspace_states_archive_size",
        ),
        CheckConstraint(
            "length(archive_sha256) = 64",
            name="ck_agent_workspace_states_archive_sha256",
        ),
        CheckConstraint(
            "length(archive_data) = archive_size",
            name="ck_agent_workspace_states_archive_length",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        primary_key=True,
    )
    archive_data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    archive_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    archive_size: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
