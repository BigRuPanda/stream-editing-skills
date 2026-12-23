import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "diarize.py"
sys.path.insert(0, str(SCRIPT.parent))
from diarize import infer


class SpeakerTranscriptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source.wav"
        self.source.touch()
        self.rttm = self.root / "turns.rttm"
        self.rttm.write_text(
            "SPEAKER excerpt 1 0.000 1.500 <NA> <NA> model_09 <NA> <NA>\n"
            "SPEAKER excerpt 1 1.250 1.000 <NA> <NA> model_03 <NA> <NA>\n"
            "SPEAKER excerpt 1 5.000 2.000 <NA> <NA> model_09 <NA> <NA>\n",
            encoding="utf-8",
        )
        self.output = self.root / "gigaam-speakers.json"

    def asr(self, name, start, end, words, track=2):
        data = {
            "source": str(self.source), "offset": start, "duration": end-start,
            "engine": "gigaam", "model": "gigaam-v4-rnnt",
            "audio_track": track, "timestamps": "token-estimates",
            "ranges": [{"in": start, "out": end}],
            "segments": [{"start": words[0][0], "end": words[-1][1],
                          "text": " ".join(word[2] for word in words),
                          "words": [{"start": a, "end": b, "text": text} for a,b,text in words]}],
        }
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_diarize(self, *inputs):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT), *map(str, inputs), "--rttm", str(self.rttm),
             "--rttm-origin", "100", "--output", str(self.output)],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_absolute_timing_and_consistent_speakers_with_overlap(self):
        first = self.asr("one.json", 100, 103, [(100.1, 100.4, "Привет"),
                         (100.5, 100.9, "всем"), (101.3, 101.45, "да"),
                         (101.7, 102, "ответ"), (102.5, 102.65, "эхо")])
        second = self.asr("two.json", 105, 107, [(105.3, 105.5, "снова")])
        before = first.read_bytes()
        result = self.run_diarize(second, first)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(first.read_bytes(), before)
        words = [word for segment in output["segments"] for word in segment["words"]]
        self.assertEqual([(w["text"], w["start"], w["speaker"], w["speaker_overlap"]) for w in words], [
            ("Привет", 100.1, "SPEAKER_01", False), ("всем", 100.5, "SPEAKER_01", False),
            ("да", 101.3, None, True), ("ответ", 101.7, "SPEAKER_02", False),
            ("эхо", 102.5, None, False), ("снова", 105.3, "SPEAKER_01", False)])
        self.assertEqual([u["text"] for u in output["speaker_utterances"]],
                         ["Привет всем", "да", "ответ", "эхо", "снова"])
        self.assertEqual([(t["start"], t["end"]) for t in output["speaker_turns"]],
                         [(100.0, 101.5), (101.25, 102.25), (105.0, 107.0)])

    def test_rejects_mixed_audio_tracks(self):
        first = self.asr("one.json", 100, 105, [(100.2, 100.3, "один")])
        other = self.asr("two.json", 105, 108, [(105.2, 105.5, "два")], track=1)
        result = self.run_diarize(first, other)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("audio track", result.stderr)
        self.assertFalse(self.output.exists())


class CommunityRecheckTests(unittest.TestCase):
    def run_models(self, primary_count, secondary_count=None, failure=None):
        test_dir = tempfile.TemporaryDirectory()
        self.addCleanup(test_dir.cleanup)
        root = Path(test_dir.name)
        executable = root / "nemo-speech.exe"
        model = root / "nemotron.gguf"
        executable.touch()
        model.touch()
        community_model = root / "community-1"
        community_model.mkdir()
        config = root / "runtime.json"
        config.write_text(json.dumps({
            "ffmpeg": "ffmpeg",
            "diarization": {
                "executable": str(executable), "model": str(model), "device": "cpu",
                "community_1": {"model": str(community_model)},
            },
        }), encoding="utf-8")

        def rttm(count):
            return "".join(f"SPEAKER audio 1 {i} 0.750 <NA> <NA> voice_{i} <NA> <NA>\n"
                           for i in range(count))

        def run_model(command, **kwargs):
            result = subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if command[0] == "ffmpeg":
                self.audio = Path(command[-1])
                self.assertEqual(command[command.index("-map") + 1], "0:a:2")
            elif Path(command[0]) == executable.resolve():
                self.assertEqual(Path(command[2]), self.audio)
                result.stdout = rttm(primary_count)
            else:
                self.assertIn(str(self.audio), command)
                self.assertIn(str(community_model.resolve()), command)
                if failure:
                    result.returncode = 1
                    result.stderr = failure
                else:
                    result.stdout = json.dumps({"rttm": rttm(secondary_count), "device": "cuda"})
            return result

        with patch("diarize.subprocess.run", side_effect=run_model):
            return infer(config, root / "source.wav", 2, 160000, 320000, None)

    def test_seven_speakers_keep_nemotron_without_recheck(self):
        turns, report = self.run_models(7)
        self.assertEqual(len(turns), 7)
        self.assertEqual(report["engine"], "nemotron-3")
        self.assertNotIn("community_1", report)

    def test_eight_speakers_switch_to_community_when_it_finds_more(self):
        turns, report = self.run_models(8, 10)
        self.assertEqual(report["nemotron_speaker_count"], 8)
        self.assertEqual(report["community_1"]["speaker_count"], 10)
        self.assertEqual(report["engine"], "pyannote-community-1")
        self.assertEqual(turns[-1], {"start": 19.0, "end": 19.75, "speaker": "SPEAKER_10"})

    def test_eight_speakers_keep_nemotron_if_recheck_finds_no_more(self):
        turns, report = self.run_models(8, 8)
        self.assertEqual(len(turns), 8)
        self.assertEqual(report["engine"], "nemotron-3")
        self.assertEqual(report["community_1"], {"status": "complete", "speaker_count": 8, "device": "cuda"})

    def test_failed_recheck_reports_the_error_and_keeps_nemotron(self):
        turns, report = self.run_models(8, failure="GPU unavailable")
        self.assertEqual(len(turns), 8)
        self.assertEqual(report["engine"], "nemotron-3")
        self.assertEqual(report["community_1"]["status"], "failed")
        self.assertIn("GPU unavailable", report["community_1"]["error"])


if __name__ == "__main__":
    unittest.main()
