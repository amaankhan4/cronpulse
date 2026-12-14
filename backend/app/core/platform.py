import asyncio
import sys
from collections.abc import Callable


def compatible_loop_factory() -> Callable[[], asyncio.AbstractEventLoop] | None:
    """Return a psycopg-compatible loop factory when the platform needs one.

    psycopg's async connections cannot run on Windows' Proactor loop. Using an explicit
    Selector loop avoids the deprecated asyncio event-loop policy API. Linux returns
    None so the runtime's default loop is used.
    """

    if sys.platform == "win32":
        return asyncio.SelectorEventLoop
    return None
