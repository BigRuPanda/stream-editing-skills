"""Compatibility entry point for stream_core.transcribe."""
from _stream_core import expose

expose(__name__, "transcribe", __file__)
