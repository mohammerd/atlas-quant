"""Run an Atlas agent worker with an operator-supplied workspace runtime factory."""
from __future__ import annotations

import importlib
import logging
import os
import signal
import socket
from threading import Event

from atlas_quant.api.database import create_database_engine, create_session_factory
from atlas_quant.api.settings import Settings
from atlas_quant.api.worker import AgentJobWorker
from atlas_quant.api.workspace_state import build_workspace_state_context_factory


def load_runtime_factory(specification: str):
    """Load module:callable; the callable returns a UUID-to-AgentRuntime factory."""
    module_name, separator, attribute = specification.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("ATLAS_AGENT_RUNTIME_FACTORY must use module.path:callable")
    module = importlib.import_module(module_name)
    builder = getattr(module, attribute, None)
    if not callable(builder):
        raise ValueError("configured runtime factory is not callable")
    runtime_factory = builder()
    if not callable(runtime_factory):
        raise ValueError("runtime factory builder must return a callable")
    return runtime_factory


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("ATLAS_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = Settings()
    if settings.database_url_value is None:
        raise RuntimeError("ATLAS_DATABASE_URL must be configured before starting a worker")
    factory_spec = os.environ.get("ATLAS_AGENT_RUNTIME_FACTORY", "").strip()
    if not factory_spec:
        raise RuntimeError("ATLAS_AGENT_RUNTIME_FACTORY must be configured")
    engine = create_database_engine(settings.database_url_value)
    if engine is None:
        raise RuntimeError("Atlas database engine could not be created")
    worker = AgentJobWorker(
        session_factory=create_session_factory(engine),
        runtime_factory=load_runtime_factory(factory_spec),
        workspace_context_factory=build_workspace_state_context_factory(engine),
        worker_id=f"{socket.gethostname()}-{os.getpid()}",
    )
    raw_poll_interval = os.environ.get("ATLAS_AGENT_POLL_INTERVAL_SECONDS", "5")
    try:
        poll_interval = float(raw_poll_interval)
    except ValueError as exc:
        raise ValueError("ATLAS_AGENT_POLL_INTERVAL_SECONDS must be numeric") from exc
    if not 0.05 <= poll_interval <= 30:
        raise ValueError("ATLAS_AGENT_POLL_INTERVAL_SECONDS must be between 0.05 and 30")

    stop_event = Event()

    def request_shutdown(_signum: int, _frame: object) -> None:
        logging.getLogger(__name__).info("Atlas agent worker received shutdown signal")
        stop_event.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    try:
        logging.getLogger(__name__).info(
            "Atlas agent worker %s started (poll_interval=%ss)",
            worker.worker_id,
            poll_interval,
        )
        worker.run_forever(
            stop_event=stop_event,
            poll_interval_seconds=poll_interval,
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
