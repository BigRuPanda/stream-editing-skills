import codecs
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
HIGHLIGHTS = ROOT / "stream-highlights-v2"
SCRIPT = HIGHLIGHTS / "scripts" / "ensure_agent_limit.py"
spec = importlib.util.spec_from_file_location("ensure_agent_limit", SCRIPT)
agent_limit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent_limit)


class AgentGateTests(unittest.TestCase):
    def run_cli(self, config, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--config", str(config), *args],
            capture_output=True, text=True, check=False,
        )

    def test_gate_table(self):
        for limit, previous_low, attempted, allowed_once, expected in (
            (31, False, False, False, "raise"),
            (31, False, False, True, "raise"),
            (32, False, False, False, "ready"),
            (40, False, False, False, "ready"),
            (32, True, True, False, "ready"),
            (None, False, False, False, "ask"),
            (None, False, False, True, "ready"),
            (None, True, True, False, "restart"),
            (None, True, True, True, "restart"),
            (31, True, True, False, "restart"),
            (31, True, True, True, "restart"),
        ):
            with self.subTest(limit=limit, attempted=attempted, allowed_once=allowed_once):
                self.assertEqual(agent_limit.gate(
                    limit, previous_low=previous_low, attempted=attempted,
                    allowed_once=allowed_once,
                ), expected)

    def test_check_limit_does_not_read_or_write_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "missing" / "config.toml"
            result = self.run_cli(config, "--check-limit", "unknown",
                                  "--previous-low", "--attempted", "--allowed-once")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "restart")
            self.assertFalse(config.parent.exists())
            config = Path(temporary) / "config.toml"
            config.write_text("invalid TOML")
            result = self.run_cli(config, "--check-limit", "32")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "ready")
            self.assertEqual(config.read_text(), "invalid TOML")

    def test_toml(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "config.toml"
            original = codecs.BOM_UTF8 + b"# keep me\r\n[agents]\r\nmax_threads = 31\r\n"
            config.write_bytes(original)
            result = self.run_cli(config)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("= 32 (updated)", result.stdout)
            self.assertEqual(config.read_bytes(), original.replace(
                b"max_threads = 31", b"max_concurrent_threads_per_session = 32",
            ))

            higher = b"[agents]\nmax_threads = 40\n"
            config.write_bytes(higher)
            result = self.run_cli(config)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("= 40 (already set)", result.stdout)
            self.assertEqual(config.read_bytes(), higher)

            malformed = b"[agents]\nmax_threads = true\n"
            config.write_bytes(malformed)
            result = self.run_cli(config)
            self.assertEqual(result.returncode, 1)
            self.assertIn("must be an integer", result.stderr)
            self.assertEqual(config.read_bytes(), malformed)

            config.write_bytes(original)
            read_bytes = Path.read_bytes

            def concurrent_read(path):
                concurrent_read.count += 1
                if concurrent_read.count == 2:
                    path.write_bytes(higher)
                return read_bytes(path)

            concurrent_read.count = 0
            with patch.object(Path, "read_bytes", concurrent_read):
                with self.assertRaisesRegex(RuntimeError, "changed during"):
                    agent_limit.raise_limit(config)
            self.assertEqual(config.read_bytes(), higher)
            self.assertEqual(list(config.parent.iterdir()), [config])

    def test_plan_only_route_and_resume_after_known_low(self):
        highlights = (HIGHLIGHTS / "SKILL.md").read_text(encoding="utf-8-sig")
        paragraphs = highlights.split("\n\n")
        gate_route = next(line for line in paragraphs if "#проверка-лимита" in line)
        self.assertTrue(gate_route.startswith("Для нового полного монтажа"))
        plan_route = next(line for line in paragraphs if "просит только план без рендера" in line)
        self.assertIn("без проверки лимита", plan_route)
        self.assertIn("перед переходом к полному монтажу", plan_route)

        parallel = (HIGHLIGHTS / "references" / "parallel.md").read_text(encoding="utf-8-sig")
        restart = next(line for line in parallel.splitlines() if line.startswith("- `restart`"))
        self.assertIn("после перезапуска", restart)
        self.assertIn("того же запуска", restart)
        self.assertIn("`--previous-low --attempted`", restart)

    def test_entrypoints(self):
        highlights = (HIGHLIGHTS / "SKILL.md").read_text(encoding="utf-8-sig")
        export, new = highlights.split("## Локальный анализ нового прогона", 1)
        self.assertIn("без проверки лимита", export)
        self.assertNotIn("ensure_agent_limit.py", export)
        self.assertIn("references/parallel.md#проверка-лимита", new)

        parallel = (HIGHLIGHTS / "references" / "parallel.md").read_text(encoding="utf-8-sig")
        self.assertIn("## Проверка лимита", parallel)
        self.assertIn("--check-limit", parallel)
        self.assertNotIn("При отсутствии подагентов сборку ведёт ведущий", parallel)
        self.assertNotIn("отдай ближайший свободный слот техническому агенту", parallel)

        thumbnails = (ROOT / "stream-highlights-with-thumbnails-v2" / "SKILL.md").read_text(
            encoding="utf-8-sig")
        self.assertIn("references/parallel.md#проверка-лимита", thumbnails)
        profiles = [p.parents[1] for p in ROOT.glob("*/references/channel.json")]
        for skill in (ROOT/"stream-shorts-v2", *profiles):
            with self.subTest(skill=skill.name):
                entry = (skill / "SKILL.md").read_text(encoding="utf-8-sig")
                self.assertNotIn("проверка-лимита", entry)
                self.assertNotIn("ensure_agent_limit.py", entry)
                if skill in profiles:
                    self.assertIn("готового материала", entry.lower())
                    self.assertNotIn("проверки лимита", entry)


if __name__ == "__main__":
    unittest.main()
