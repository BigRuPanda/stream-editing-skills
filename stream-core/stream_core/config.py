from pathlib import Path


def resolve_config(explicit: Path | None, scripts: Path) -> Path:
    return Path(explicit or scripts / "asr-local.json").resolve(strict=True)
