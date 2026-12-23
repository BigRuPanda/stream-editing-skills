"""Run a local pyannote Community-1 snapshot on the diarization WAV."""

import argparse
import json
import os
from pathlib import Path
import sys
import wave


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--packages", type=Path)
    args = parser.parse_args()
    if args.packages:
        sys.path.insert(0, str(args.packages.resolve(strict=True)))
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["PYANNOTE_METRICS_ENABLED"] = "0"

    import numpy as np
    import torch
    from pyannote.audio import Pipeline

    # FFmpeg already extracted this mono PCM WAV for Nemotron. Feed samples to
    # pyannote directly so the Windows worker does not need a TorchCodec decoder.
    with wave.open(str(args.audio), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise ValueError("Community-1 expects a 16 kHz mono PCM16 WAV")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32)
    samples /= 32768

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cpu":
        torch.set_num_threads(4)
    pipeline = Pipeline.from_pretrained(args.model.resolve(strict=True))
    pipeline.to(torch.device(device))
    result = pipeline({
        "waveform": torch.from_numpy(samples).unsqueeze(0),
        "sample_rate": 16000,
        "uri": "source",
    })
    print(json.dumps({"rttm": result.speaker_diarization.to_rttm(), "device": device}))


if __name__ == "__main__":
    if __package__:
        from .cli_text import configure_text_streams
    else:
        from cli_text import configure_text_streams
    configure_text_streams()
    main()
