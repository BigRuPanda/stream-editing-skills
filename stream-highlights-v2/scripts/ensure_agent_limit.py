import argparse
import codecs
import os
from pathlib import Path
import stat
import sys
import tempfile


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets" / "tomlkit-0.13.3-py3-none-any.whl"))
import tomlkit


MINIMUM = 32
KEY = "max_concurrent_threads_per_session"
LEGACY_KEY = "max_threads"


def codex_config():
    root = os.environ.get("CODEX_HOME")
    return (Path(root).expanduser() if root else Path.home() / ".codex") / "config.toml"


def gate(limit: int | None, *, previous_low: bool, attempted: bool, allowed_once: bool) -> str:
    if limit is not None and limit >= MINIMUM:
        return "ready"
    if limit is not None or previous_low:
        return "restart" if attempted else "raise"
    return "ready" if allowed_once else "ask"


def parse_limit(value: str) -> int | None:
    if value == "unknown":
        return None
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected an integer or unknown") from None


def raise_limit(config: Path) -> tuple[int, bool]:
    config = config.expanduser().resolve()
    try:
        original = config.read_bytes()
        mode = stat.S_IMODE(config.stat().st_mode)
    except FileNotFoundError:
        original = None
        mode = None

    contents = original or b""
    document = tomlkit.parse(contents.decode("utf-8-sig"))
    agents = document.get("agents")
    if agents is None:
        agents = tomlkit.table()
        document["agents"] = agents
    if not isinstance(agents, dict):
        raise ValueError("Codex [agents] must be a TOML table")

    current = agents.get(KEY, agents.get(LEGACY_KEY))
    if current is not None and (not isinstance(current, int) or isinstance(current, bool)):
        raise ValueError("Codex subagent limit must be an integer")
    if current is not None and current >= MINIMUM:
        return current, False

    agents[KEY] = MINIMUM
    if LEGACY_KEY in agents:
        del agents[LEGACY_KEY]

    updated = tomlkit.dumps(document)
    if b"\r\n" in contents:
        updated = updated.replace("\r\n", "\n").replace("\n", "\r\n")
    encoded = updated.encode("utf-8")
    if contents.startswith(codecs.BOM_UTF8):
        encoded = codecs.BOM_UTF8 + encoded

    config.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=config.parent, prefix=".stream-highlights-", delete=False) as output:
        destination = Path(output.name)
        try:
            output.write(encoded)
            output.close()
            if mode is not None:
                destination.chmod(mode)
            try:
                latest = config.read_bytes()
            except FileNotFoundError:
                latest = None
            if latest != original:
                raise RuntimeError("Codex config changed during the update. Run the check again.")
            os.replace(destination, config)
        finally:
            destination.unlink(missing_ok=True)
    return MINIMUM, True


def main():
    parser = argparse.ArgumentParser(
        description="Check the observed session capacity, or raise the Codex config limit to at least 32"
    )
    parser.add_argument("--config", type=Path, help="Path to config.toml")
    parser.add_argument("--check-limit", metavar="N|unknown", type=parse_limit, default=argparse.SUPPRESS)
    parser.add_argument("--previous-low", action="store_true")
    parser.add_argument("--attempted", action="store_true")
    parser.add_argument("--allowed-once", action="store_true")
    args = parser.parse_args()
    if hasattr(args, "check_limit"):
        print(gate(args.check_limit, previous_low=args.previous_low,
                   attempted=args.attempted, allowed_once=args.allowed_once))
        return
    if args.previous_low or args.attempted or args.allowed_once:
        parser.error("--previous-low, --attempted and --allowed-once require --check-limit")

    config = args.config or codex_config()
    try:
        value, changed = raise_limit(config)
    except (OSError, ValueError, RuntimeError, tomlkit.exceptions.TOMLKitError) as error:
        parser.exit(1, f"Could not update {config}: {error}\n")
    status = "updated" if changed else "already set"
    print(f"{config}: agents.{KEY} = {value} ({status})")


if __name__ == "__main__":
    import _stream_core
    from stream_core.cli_text import configure_text_streams
    configure_text_streams()
    main()
