"""Start the shared Atlas public-market data worker."""

from __future__ import annotations

import asyncio
import logging

from atlas_quant.market_data.worker import MarketDataWorkerConfig, run_market_data_worker


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = MarketDataWorkerConfig.from_environment()
    logging.getLogger(__name__).info(
        "Starting Atlas market-data worker for exchanges=%s symbols=%d",
        ",".join(config.exchanges),
        len(config.symbols),
    )
    try:
        asyncio.run(run_market_data_worker(config))
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Atlas market-data worker stopped")


if __name__ == "__main__":
    main()
