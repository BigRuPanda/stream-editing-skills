import hashlib
import json
import os
import sys
from pathlib import Path


RATE = 16000
CORE = 16 * RATE
CONTEXT = 2 * RATE
MODEL_ID = "gigaam-v4-rnnt"
FRAME_STEP = 0.04
_dll_handles = []


class GigaAMSession:
    """Keep the local recognizer available for one sequence of speech operations."""

    def __init__(self, runtime_config, device, model=None):
        self._config_path = Path(runtime_config).resolve()
        config_bytes = self._config_path.read_bytes()
        self._config_hash = hashlib.sha256(config_bytes).hexdigest()
        self.config = json.loads(config_bytes)
        self.device = device
        self.model = model
        self._run_id = None
        self._configured = False
        self._loaded = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._loaded = None

    def bind_repeat(self, run_id, config, config_hash, device):
        if (self._config_path != Path(config).resolve() or self._config_hash != config_hash
                or self.device != device or self._run_id not in (None, run_id)
                or (self.model is not None
                    and Path(self.model).resolve() != Path(self.config["models"]["gigaam"]).resolve())):
            raise ValueError("Incompatible GigaAM session for this run")
        self._run_id = run_id

    def load(self):
        if self._loaded is None:
            if not self._configured:
                configure_runtime(self.config, self.device)
                self._configured = True
            path = (self.model or Path(self.config["models"]["gigaam"])).resolve(strict=True)
            self._loaded = load_recognizer(path, self.device)
        return self._loaded


def configure_runtime(config, device):
    paths = [str(Path(entry).resolve(strict=True)) for entry in config.get("python_paths", [])]
    sys.path[:] = [*paths, *(path for path in sys.path if path not in paths)]
    if device == "cuda" and os.name == "nt":
        libraries = [str(Path(entry).resolve(strict=True)) for entry in config.get("dll_paths", [])]
        os.environ["PATH"] = os.pathsep.join([*libraries, os.environ.get("PATH", "")])
        _dll_handles.extend(os.add_dll_directory(path) for path in libraries)


def load_recognizer(model_path, device):
    try:
        import onnx_asr
        import onnxruntime as ort
    except ImportError as error:
        raise RuntimeError("Install or locate the local onnx-asr and ONNX Runtime environment") from error

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    providers = ["CPUExecutionProvider"]
    if device == "cuda":
        if "CUDAExecutionProvider" not in ort.get_available_providers():
            raise RuntimeError(f"{MODEL_ID}: ONNX Runtime has no CUDA provider")
        providers.insert(0, ("CUDAExecutionProvider", {"cudnn_conv_algo_search": "HEURISTIC", "use_tf32": 0}))

    encoder_loaded = False
    create_session = ort.InferenceSession

    def checked_session(path, *args, **kwargs):
        nonlocal encoder_loaded
        session = create_session(path, *args, **kwargs)
        if device == "cuda":
            session.disable_fallback()
            if isinstance(path, (str, Path)):
                name = Path(path).name
                if any(part in name for part in ("encoder", "decoder", "joint")):
                    if "CUDAExecutionProvider" not in session.get_providers():
                        raise RuntimeError(f"{MODEL_ID}: {name} could not start on CUDA")
                    encoder_loaded |= "encoder" in name
        return session

    # onnx-asr creates its ONNX Runtime sessions inside load_model.
    ort.InferenceSession = checked_session
    try:
        recognizer = onnx_asr.load_model(MODEL_ID, path=model_path, providers=providers,
                                         sess_options=options).with_timestamps()
    finally:
        ort.InferenceSession = create_session
    if device == "cuda" and not encoder_loaded:
        raise RuntimeError(f"{MODEL_ID}: could not verify CUDA on the encoder")
    return recognizer, FRAME_STEP


def word_spans(tokens, timestamps, frame_step, duration):
    text = ""
    start = end = 0.0
    for token, at in zip(tokens, timestamps, strict=True):
        at = float(at)
        for char in token.replace("▁", " "):
            if char.isspace():
                if text and start < end:
                    yield text, start, end
                text = ""
            else:
                if not text:
                    start = at
                text += char
                end = min(duration, at + frame_step)
    if text and start < end:
        yield text, start, end


def recognize_pcm(recognizer, frame_step, pcm):
    result = recognizer.recognize(pcm, sample_rate=RATE)
    return word_spans(result.tokens or [], result.timestamps or [], frame_step, len(pcm) / RATE)


def recognize_ranges(recognizer, frame_step, raw, origin, ranges, shift):
    import numpy as np

    limit = origin + raw.stat().st_size // 2
    seen = set()
    records = []
    with raw.open("rb") as audio:
        for left, right in ranges:
            right = min(right, limit)
            boundary = (left - shift) // CORE * CORE + shift
            for cell in range(boundary, right, CORE):
                start, end = max(left, cell), min(right, cell + CORE)
                begin, finish = max(origin, start - CONTEXT), min(limit, end + CONTEXT)
                audio.seek((begin - origin) * 2)
                pcm = np.frombuffer(audio.read((finish - begin) * 2), dtype="<i2").astype(np.float32) / 32768
                if not pcm.size:
                    continue
                words = []
                for text, a, b in recognize_pcm(recognizer, frame_step, pcm):
                    first, last = begin + round(a * RATE), begin + round(b * RATE)
                    mid = (first + last) // 2
                    # Keep a word straddling an actual edit. Inside a range, the core owns it once.
                    left_ok = mid >= start or (start == left and last > left and first < left)
                    right_ok = mid < end or (end == right and first < right and last > right)
                    if not (left_ok and right_ok and first < last):
                        continue
                    item = (round(first / RATE, 3), round(last / RATE, 3), text)
                    if item not in seen and item[0] < item[1]:
                        seen.add(item)
                        words.append({"start": item[0], "end": item[1], "text": text})
                if words:
                    records.append({"start": words[0]["start"], "end": max(w["end"] for w in words),
                                    "text": " ".join(w["text"] for w in words), "words": words,
                                    "window": {"in": begin / RATE, "out": finish / RATE}})
    return records
