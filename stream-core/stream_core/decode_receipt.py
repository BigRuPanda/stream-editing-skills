"""Persist a successful full FFmpeg decode for the exact MP4 bytes."""

import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile


def _receipt_path(path):
    return path.with_name(f".{path.name}.decode.json")


def _file_state(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _fingerprint(path):
    with path.open("rb") as media:
        before = os.fstat(media.fileno())
        digest = hashlib.file_digest(media, "sha256").hexdigest()
        after = os.fstat(media.fileno())
        # Windows reports different ctime values for a path and an open handle.
        original = _file_state(before)
        if (original != _file_state(after) or original != _file_state(path.stat())
                or before.st_ctime_ns != after.st_ctime_ns):
            raise ValueError(f"MP4 changed during full-decode verification: {path}")
    return (*original, before.st_ctime_ns), digest


def verify_full_decode(path, decode, *, force=False):
    """Reuse a receipt only after hashing the current file, or decode it in full."""
    receipt = _receipt_path(path)
    before, digest = _fingerprint(path)
    expected = {"kind": "ffmpeg-full-decode-v1", "sha256": digest}
    if force:
        receipt.unlink(missing_ok=True)
    else:
        try:
            if json.loads(receipt.read_text(encoding="utf-8")) == expected:
                return
        except (OSError, ValueError, RecursionError):
            pass

    decode()
    if _fingerprint(path) != (before, digest):
        raise ValueError(f"MP4 changed during full-decode verification: {path}")

    _write_receipt(receipt, (json.dumps(expected) + "\n").encode("utf-8"))


def _write_receipt(receipt, payload):
    try:
        handle = tempfile.NamedTemporaryFile(dir=receipt.parent, prefix=f"{receipt.name}.",
                                             suffix=".tmp", delete=False)
        scratch = Path(handle.name)
        try:
            with handle:
                handle.write(payload)
            scratch.replace(receipt)
        finally:
            scratch.unlink(missing_ok=True)
    except OSError as error:
        # A readable package can be verified without persisting the result.
        if not isinstance(error, PermissionError) and error.errno != errno.EROFS:
            raise


def carry_decode_receipt(old_movie, identical_copy):
    """Carry the receipt to a copy whose bytes will be checked during verification."""
    try:
        payload = _receipt_path(old_movie).read_bytes()
    except OSError:
        return
    _write_receipt(_receipt_path(identical_copy), payload)


def promote_verified_video(staged, output):
    """Publish a verified export and carry its content receipt to the final name."""
    staged.replace(output)
    try:
        _receipt_path(staged).replace(_receipt_path(output))
    except OSError as error:
        if not isinstance(error, (FileNotFoundError, PermissionError)) and error.errno != errno.EROFS:
            raise
