"""Write a local configuration using verified executables and speech model files."""
import argparse
import json
from pathlib import Path
import shutil
import sys

MODEL_FILES = ("config.json", "v4_rnnt_encoder.onnx", "v4_rnnt_decoder.onnx",
               "v4_rnnt_joint.onnx", "v4_rnnt_vocab.txt")
FORMATS = ("stream-highlights-v2", "stream-shorts-v2")


def executable(value: str) -> str:
    path = shutil.which(value)
    if path is None:
        raise ValueError(f"Исполняемый файл недоступен: {value}")
    return str(Path(path).resolve())


def write_configs(root: Path, model: Path, ffmpeg: str, ffprobe: str) -> list[Path]:
    model = model.resolve(strict=True)
    missing = [name for name in MODEL_FILES if not (model / name).is_file()]
    if missing:
        raise ValueError("В каталоге GigaAM отсутствуют файлы: " + ", ".join(missing))
    targets = [root / name / "scripts" / "asr-local.json" for name in FORMATS]
    for path in targets:
        if not path.parent.is_dir():
            raise ValueError(f"Установи скиллы соседними папками: {path.parent}")
    pending = [path for path in targets if not path.exists()]
    if not pending:
        return []
    config = {
        "python": str(Path(sys.executable).absolute()),
        "ffmpeg": executable(ffmpeg),
        "ffprobe": executable(ffprobe),
        "models": {"gigaam": str(model)},
    }
    for path in pending:
        with path.open("x", encoding="utf-8", newline="\n") as out:
            json.dump(config, out, ensure_ascii=False, indent=2)
            out.write("\n")
    return pending


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    try:
        for path in write_configs(Path(__file__).resolve().parents[1], args.model_dir,
                                  args.ffmpeg, args.ffprobe):
            print(path)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
