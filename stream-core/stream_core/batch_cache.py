"""Read-only inputs shared by concurrent operations for one invocation."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

from . import read_json
from .media_identity import file_identity


class Reads:
    def __init__(self):
        self.guard = Lock()
        self.locks = {}
        self.values = {}

    def get(self, key, load):
        with self.guard:
            lock = self.locks.setdefault(key, Lock())
        with lock:
            if key not in self.values:
                self.values[key] = load()
            return self.values[key]


_scope = ContextVar('batch_inputs', default=None)


@contextmanager
def batch_scope(run_id: str):
    current = _scope.get()
    if current and current[0] == run_id:
        yield
        return
    token = _scope.set((run_id, Reads()))
    try:
        yield
    finally:
        _scope.reset(token)


def once(key, load):
    current = _scope.get()
    return current[1].get(key, load) if current else load()


def cached_json(path):
    path = Path(path).resolve(strict=True)
    identity = file_identity(path)

    def load():
        data = read_json(path)
        if file_identity(path) != identity:
            raise ValueError(f'Input changed: {path}')
        return data

    return once(('json', path, tuple(identity)), load)
