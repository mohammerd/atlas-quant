"""ASGI application factory for the Atlas API."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import Engine

from atlas_quant.api.agent_sessions import router as agent_sessions_router
from atlas_quant.api.agent_jobs import router as agent_jobs_router
from atlas_quant.api.auth import NeonAuthTokenVerifier
from atlas_quant.api.database import create_database_engine, create_session_factory
from atlas_quant.api.daily_account_baselines import router as daily_account_baselines_router
from atlas_quant.api.execution import router as execution_router
from atlas_quant.api.execution_orders import router as execution_orders_router
from atlas_quant.api.health import router as health_router
from atlas_quant.api.exchange_connections import router as exchange_connections_router
from atlas_quant.api.market_stream import router as market_stream_router
from atlas_quant.api.markets import router as markets_router
from atlas_quant.api.profile import router as profile_router
from atlas_quant.api.settings import Settings
from atlas_quant.api.trading_mandates import router as trading_mandates_router
from atlas_quant.market_data.redis_bus import RedisMarketDataBus


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create an API instance with explicit configuration and isolated state."""
    config = settings or Settings()
    engine: Engine | None = create_database_engine(config.database_url_value)
    market_data_bus = (
        RedisMarketDataBus.from_url(config.market_data_redis_url_value)
        if config.market_data_redis_url_value
        else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if market_data_bus is not None:
                await market_data_bus.close()
            if engine is not None:
                engine.dispose()

    app = FastAPI(
        title="Atlas Quant API",
        description="Quantitative research, public market data and portfolio services for Atlas Quant.",
        version="0.1.0",
        docs_url="/docs" if config.environment != "production" else None,
        redoc_url="/redoc" if config.environment != "production" else None,
        openapi_url="/openapi.json" if config.environment != "production" else None,
        lifespan=lifespan,
    )
    app.state.settings = config
    app.state.database_engine = engine
    app.state.session_factory = create_session_factory(engine) if engine is not None else None
    app.state.market_data_bus = market_data_bus
    app.state.neon_auth_verifier = (
        NeonAuthTokenVerifier(
            jwks_url=config.neon_auth_jwks_url,
            issuer=config.neon_auth_issuer,
        )
        if config.neon_auth_jwks_url and config.neon_auth_issuer
        else None
    )
    app.include_router(health_router)
    app.include_router(markets_router)
    app.include_router(market_stream_router)
    app.include_router(exchange_connections_router)
    app.include_router(daily_account_baselines_router)
    app.include_router(execution_router)
    app.include_router(execution_orders_router)
    app.include_router(profile_router)
    app.include_router(agent_sessions_router)
    app.include_router(agent_jobs_router)
    app.include_router(trading_mandates_router)

    if config.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(config.cors_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Last-Event-ID"],
        )

    return app


app = create_app()
