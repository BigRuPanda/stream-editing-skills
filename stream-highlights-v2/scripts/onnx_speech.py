"""Compatibility entry point for stream_core.onnx_speech."""
from _stream_core import expose

expose(__name__, "onnx_speech", __file__)
