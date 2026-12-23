"""Cooperative filesystem claims. Never remove another process's lock."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import os
import time

_wait = ContextVar('wait_for_write', default=True)
_held = ContextVar('held_writes', default=())


@contextmanager
def policy(*, wait: bool):
    token = _wait.set(wait)
    try:
        yield
    finally:
        _wait.reset(token)


@contextmanager
def exclusive(path: Path, *, wait: bool = True):
    path = Path(path).absolute()
    deadline = time.monotonic() + 60
    while True:
        try:
            file = path.open('x')
            break
        except FileExistsError:
            if not wait or not _wait.get() or path in _held.get() or time.monotonic() >= deadline:
                raise FileExistsError(f'Busy: {path}') from None
            time.sleep(.04)
    token = _held.set((*_held.get(), path))
    try:
        with file:
            owned = os.fstat(file.fileno())
            yield
    finally:
        _held.reset(token)
        try:
            if os.path.samestat(owned, path.stat()):
                path.unlink()
        except FileNotFoundError:
            pass
