"""Compatibility entry point for stream_core.diarize."""
from _stream_core import expose

expose(__name__, "diarize", __file__)
