"""Role routes and export fixtures captured before common helpers were extracted."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SHORTS = ROOT / "stream-shorts-v2"
LONG = ROOT / "stream-highlights-v2"
COVERS = ROOT / "stream-highlights-with-thumbnails-v2"
COMMON = "../stream-core/README.md#готовые-окна-и-отбор"


def read(path):
    return path.read_text(encoding="utf-8-sig")


# Probe each format in a clean interpreter. The adapters have identical module names.
PROBE = r'''
from array import array
from fractions import Fraction
from io import BytesIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from media_export import audio_position, write_silence, clip_frames, crop_filter
from premiere_project import fade_keys
from verify_mute_audio import merged_windows, mix_window

class Sink(BytesIO):
    def write(self, data):
        sizes.append(len(data))
        return super().write(data)

sizes = []
sink = Sink()
write_silence(sink, 0)
write_silence(sink, 262145)
try:
    write_silence(sink, -1)
except ValueError as exc:
    error = str(exc)
events = [dict(at=i, end=i+200, word_in=10, word_out=380, **{"in": 60, "out": 260})
          for i in [18000, 1000, 6000]]
groups = [(a, b, [item[2]["at"] for item in entries]) for a, b, entries in merged_windows(events, 20000)]
clip = {"at": 1, "in": 5, "out": 10, "fade_in": 2, "fade_out": 2}
tools = SimpleNamespace(read_pcm=lambda path, offset, count: array("h", [20, -40] * count))
mix = mix_window(tools, Path("."), "audio", [([clip], "samples")], Fraction(60), 0, 7)
functions = (audio_position, write_silence, clip_frames, crop_filter, fade_keys, merged_windows, mix_window)
print(json.dumps([[audio_position(i, fps) for fps in (Fraction(60), Fraction(30000, 1001))
                   for i in (0, 1, 12345)], sizes, any(sink.getvalue()), error,
                  clip_frames(clip), clip_frames(dict(clip, replay=True)),
                  crop_filter(dict(width=10, height=20, left=1, top=3)), fade_keys(clip, .5),
                  groups, mix, sorted({f.__module__ for f in functions})]))
'''


class SkillContracts(unittest.TestCase):
    def test_role_routes(self):
        # Each row binds the documented action to its command, role and reference.
        routes = [
            (SHORTS / "SKILL.md", "музыки", "дождись", "поиском моментов", "монтажом"),
            (LONG / "SKILL.md", "Перед анализом", "одним сообщением", "без подписи", "Дождись ответа"),
            (LONG / "references/parallel.md", "готовые окна ASR", "только материалы текущего прогона", "версией", "карту"),
            (LONG / "references/parallel.md", "Только ведущий", "карту", "поправки", "после своего независимого просмотра"),
            (ROOT / "stream-core/references/agents.md", "remarks.md", "шкалу времени", "версию", "проверяющий"),
            (SHORTS / "SKILL.md", "audit --only cuts", "одному", "до `freeze`", "references/boundaries.md"),
            (SHORTS / "SKILL.md", "`render`", "GigaAM", "Прослушай спорные слова", "references/censorship.md"),
            (SHORTS / "references/boundaries.md", "Ведущий", "тот же проверяющий", "agents.md#замечания", "freeze"),
            (LONG / "SKILL.md", "analyze", "GigaAM", "сам изучает", "references/events.md"),
            (LONG / "SKILL.md", "после обзора", "состав серии", "запусти редакторов"),
            (LONG / "references/parallel.md", "review-draft", "проверяющему", "`cuts`", "`speech`", "plan.md"),
            (LONG / "references/parallel.md", "preview-zoom", "проверяющий", "журнал", "censorship.md"),
            (LONG / "references/parallel.md", "agents.md#продолжение", "того же агента", "prepare", "deliver"),
            (COVERS / "SKILL.md", "одного художника", "build", "одновременно", "тем же художником"),
        ]
        missing_steps = [(str(path.relative_to(ROOT)), keys) for path, *keys in routes
                         if not any(all(key.casefold() in line.casefold() for key in keys) for line in read(path).splitlines())]
        self.assertEqual(missing_steps, [])
        for skill in (LONG, SHORTS):
            entry = read(skill / "SKILL.md")
            self.assertIn(COMMON, entry)
            self.assertIn("diarization.md#редакторская-карта", entry)
        self.assertIn("Отдельного агента по спикерам нет", read(ROOT / "stream-core/references/diarization.md"))
        for ref in (LONG / "references/events.md", LONG / "references/parallel.md",
                    SHORTS / "references/editorial.md", SHORTS / "references/boundaries.md"):
            self.assertIn("../" + COMMON, read(ref))

    def test_channel_profiles_delegate_to_base_skills(self):
        for kind in ("shorts", "highlights"):
            self.assertIn(f"check-package --format {kind}", read(ROOT/"stream-core/README.md"))
        for profile in ROOT.glob("*/references/channel.json"):
            directory = profile.parents[1]
            data = json.loads(read(profile))
            entry = read(directory/"SKILL.md")
            self.assertIn("references/channel.json", entry)
            self.assertIn("../youtube-publish/SKILL.md", entry)
            self.assertIn("только файлы", entry.lower())
            self.assertEqual(entry.count("../stream-core/README.md#проверка-готовой-серии"), 1)
            self.assertNotIn("check-package", entry)
            for kind in ("shorts","highlights"):
                if kind not in data:
                    continue
                route = f"references/{kind}.md"
                self.assertIn(route, entry)
                body = read(directory/route)
                if kind == "shorts":
                    self.assertIn("../../stream-shorts-v2/SKILL.md",body)
                    self.assertIn("pick",body)
                elif data[kind].get("require_thumbnail"):
                    self.assertIn("../../stream-highlights-with-thumbnails-v2/SKILL.md",body)
                    self.assertIn("files.thumbnail",body)
                for skill in (LONG, SHORTS):
                    self.assertNotIn("../"+directory.name+"/",read(skill/"SKILL.md"))

    def test_finalize_only_after_span(self):
        for path, checkpoints in (
            (ROOT / "stream-core/README.md", ("## Готовые окна и отбор", "пока идёт анализ", "последнего окна",
                                               "Окончательный отбор")),
            (SHORTS / "references/editorial.md", ("Первый проход", "Второй проход", "последнего окна",
                                                  "зафиксируй отбор")),
            (LONG / "references/parallel.md", ("готовые окна", "последнего окна", "утверждает состав выпусков")),
            (LONG / "references/parallel.md", ("нейтральное задание", "весь черновик", "После фиксации находок",
                                              "preview-zoom", "agents.md#замечания")),
        ):
            with self.subTest(path=path):
                text = read(path)
                positions = [text.find(phrase) for phrase in checkpoints]
                self.assertNotIn(-1, positions, checkpoints)
                self.assertEqual(sorted(positions), positions)

    def test_export_parity(self):
        old_results = [
            [0, 800, 9876000, 0, 1602, 19771752], [1048576, 4], False,
            "Overlapping audio on a single track", 5, 10, "crop=10:20:1:3:exact=1",
            {"5": 0.0, "7": .5, "8": .5, "10": 0.0},
            [[0, 11120, [1000, 6000]], [13150, 20000, [18000]]],
            [0, 0, 0, 0, 10, -20, 20, -40, 20, -40, 10, -20, 0, 0],
        ]
        with tempfile.TemporaryDirectory() as cwd:
            for skill in (SHORTS, LONG):
                with self.subTest(skill=skill.name):
                    raw = subprocess.check_output([sys.executable, "-B", "-c", PROBE, str(skill / "scripts")],
                                                  cwd=cwd)
                    *new_results, owners = json.loads(raw)
                    self.assertEqual(old_results, new_results)
                    self.assertEqual(owners, ["stream_core.export_common"])
