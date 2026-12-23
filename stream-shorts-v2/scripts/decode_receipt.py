"""Compatibility entry point for stream_core.decode_receipt."""
from _stream_core import expose

expose(__name__, "decode_receipt", __file__)
