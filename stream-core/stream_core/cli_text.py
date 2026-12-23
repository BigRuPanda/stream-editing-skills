"""UTF-8 CLI streams. Importing the package has no effect on a host process."""
import sys


def configure_text_streams(*, stdin=False) -> None:
    streams = [sys.stdout, sys.stderr]
    if stdin:
        streams.append(sys.stdin)
    for stream in streams:
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='backslashreplace' if stream is sys.stderr else 'strict')
