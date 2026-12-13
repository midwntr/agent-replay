"""``@recorded_tool`` decorator.

The decorator routes a Python tool through the active :class:`Session` using a
context variable. Outside a session it simply calls the function.
"""

from __future__ import annotations

import functools
import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator, TypeVar

from .session import Session

_current: ContextVar[Session | None] = ContextVar("agent_replay_session", default=None)

F = TypeVar("F", bound=Callable[..., Any])


@contextmanager
def use_session(session: Session) -> Iterator[Session]:
    token = _current.set(session)
    try:
        yield session
    finally:
        _current.reset(token)


def current_session() -> Session | None:
    return _current.get()


def recorded_tool(*, side_effect: bool = False) -> Callable[[F], F]:
    def decorate(function: F) -> F:
        signature = inspect.signature(function)

        @functools.wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            session = _current.get()
            if session is None:
                return function(*args, **kwargs)
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            arguments = dict(bound.arguments)
            arguments.pop("self", None)
            return session.tool(
                function.__name__,
                arguments,
                lambda **kw: function(*args, **kwargs),
                side_effect=side_effect,
            )

        return wrapper  # type: ignore[return-value]

    return decorate
