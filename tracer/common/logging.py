import logging
import sys
from typing import Any, cast

import structlog

from tracer.common.settings import Settings

MIN_HIDDEN = 8
HIDDEN = "[hidden]"


def hide(value: Any, held: list[str]) -> Any:
    if isinstance(value, str):
        for secret in held:
            value = value.replace(secret, HIDDEN)
        return value
    if isinstance(value, dict):
        return {key: hide(item, held) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [hide(item, held) for item in value]
    return value


def configure_logging(settings: Settings | None = None, level: str = "INFO") -> None:
    held = [s for s in settings.held_secrets() if len(s) >= MIN_HIDDEN] if settings else []

    def redact(_: Any, __: str, event: structlog.typing.EventDict) -> structlog.typing.EventDict:
        return cast(structlog.typing.EventDict, hide(dict(event), held))

    logging.basicConfig(stream=sys.stdout, level=level, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.PrintLoggerFactory(),
    )


def get_logger(name: str) -> structlog.typing.FilteringBoundLogger:
    return cast(structlog.typing.FilteringBoundLogger, structlog.get_logger(name))
