import random
import time

import httpx


# Reserve time for persisting the worker's sent-chunk checkpoint.
OUTBOUND_DEADLINE_MARGIN_SECONDS = 0.1
MAX_OUTBOUND_ATTEMPTS = 2


def resolve_outbound_deadline(deadline: float | None, default_timeout: float) -> float:
    if deadline is not None:
        return deadline
    return time.monotonic() + default_timeout


def outbound_request_timeout(deadline: float, configured_timeout: float) -> float:
    remaining = deadline - time.monotonic() - OUTBOUND_DEADLINE_MARGIN_SECONDS
    return min(configured_timeout, remaining)


def retry_delay(retry_number: int) -> float:
    backoff = min(0.1 * (2**retry_number), 0.4)
    return random.uniform(backoff, min(backoff * 2, 0.5))


def retry_fits_budget(delay: float, deadline: float, request_timeout: float) -> bool:
    return (
        time.monotonic() + delay + request_timeout + OUTBOUND_DEADLINE_MARGIN_SECONDS
        <= deadline
    )


def is_preconnect_error(exc: httpx.HTTPError) -> bool:
    return isinstance(
        exc,
        (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout),
    )
