from sqlalchemy import Engine, create_engine

from tracer.common.settings import Settings


def make_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True, future=True)


def api_engine(settings: Settings) -> Engine:
    return make_engine(settings.db.api_url.get_secret_value())


def worker_engine(settings: Settings) -> Engine:
    return make_engine(settings.db.worker_url.get_secret_value())


def gateway_engine(settings: Settings) -> Engine:
    return make_engine(settings.db.gateway_url.get_secret_value())


def models_engine(settings: Settings) -> Engine:
    return make_engine(settings.db.models_url.get_secret_value())
