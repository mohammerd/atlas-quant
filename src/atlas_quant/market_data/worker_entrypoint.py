"""Start the shared Atlas public-market data worker."""

from __future__ import annotations

import asyncio
import logging
import signal

from atlas_quant.market_data.worker import MarketDataWorkerConfig, run_market_data_worker


async def _run_until_shutdown(config: MarketDataWorkerConfig) -> None:
    """Wait for Vercel's termination signal and close worker resources cleanly."""
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals: list[signal.Signals] = []
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop_event.set)
            installed_signals.append(signum)
        except (NotImplementedError, RuntimeError):
            logging.getLogger(__name__).warning(
                "Could not install handler for %s", signum.name
            )
    try:
        await run_market_data_worker(config, stop_event=stop_event)
    finally:
        for signum in installed_signals:
            loop.remove_signal_handler(signum)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = MarketDataWorkerConfig.from_environment()
    logging.getLogger(__name__).info(
        "Starting Atlas market-data worker for exchanges=%s symbols=%d "
        "flush_interval_seconds=%s max_stream_events=%d",
        ",".join(config.exchanges),
        len(config.symbols),
        config.flush_interval_seconds,
        config.max_stream_events,
    )
    try:
        asyncio.run(_run_until_shutdown(config))
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Atlas market-data worker stopped")


if __name__ == "__main__":
    main()
