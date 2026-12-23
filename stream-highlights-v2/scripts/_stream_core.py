"""Load the sibling package regardless of the current working directory."""
from importlib import import_module
from pathlib import Path
import runpy
import sys

library = Path(__file__).resolve().parents[2] / "stream-core"
if not (library / "stream_core" / "__init__.py").is_file():
    raise ImportError(f"Install the matching stream-core directory at {library}")
if str(library) not in sys.path:
    sys.path.insert(0, str(library))


def expose(alias, name, filename):
    target = "stream_core." + name
    if alias == "__main__":
        if name in {"diarize", "transcribe"} and not any(
                a == "--runtime-config" or a.startswith("--runtime-config=") for a in sys.argv):
            sys.argv.extend(["--runtime-config", str(Path(filename).with_name("asr-local.json"))])
        runpy.run_module(target, run_name="__main__")
    else:
        sys.modules[alias] = import_module(target)
