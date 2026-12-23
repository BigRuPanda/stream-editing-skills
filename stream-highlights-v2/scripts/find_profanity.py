"""Compatibility entry point for stream_core.find_profanity."""
from _stream_core import expose

expose(__name__, "find_profanity", __file__)
