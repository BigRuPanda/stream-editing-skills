import errno
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def write_json(path, value):
    path = path.resolve()
    output = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                         dir=path.parent, prefix=".youtube-", suffix=".tmp")
    temp = Path(output.name)
    try:
        with output:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write("\n")
        for attempt in range(10):
            try:
                temp.replace(path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 9:
                    raise
                # A concurrent reader can briefly prevent replacement on Windows.
                time.sleep(.05)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def journal_lock(path):
    """Serialize journal mutations. The OS releases the lock if the process exits."""
    path = path.resolve()
    lock_path = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + 15
    # Keep the same lock file for every process, including after failures.
    with lock_path.open("a+b") as lock:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                require(time.monotonic() < deadline, f"Журнал занят, повтори команду — {path}")
                time.sleep(.05)
        yield


def file_stamp(path):
    require(path.is_file(), f"Нет готового файла — {path}")
    stat = path.stat()
    require(stat.st_size > 0, f"Пустой файл — {path}")
    return [stat.st_size, stat.st_mtime_ns]


