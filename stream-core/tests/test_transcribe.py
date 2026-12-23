import json
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from media_fixture import CFG, MediaFixture
from stream_core.transcribe import RATE, save_transcript


class TranscriptionTiming(MediaFixture):
    def setUp(self):
        super().setUp()
        self.source = self.root / "offset.mp4"
        # Container starts at 1.7 s. On the second track the impulse is 4.5 s
        # into the sound, 4.625 s into playback. The last 250 ms have no audio.
        subprocess.run([
            CFG["ffmpeg"], "-v", "error", "-itsoffset", "1.7", "-f", "lavfi", "-i",
            "color=s=128x72:r=60:d=6", "-itsoffset", "1.7", "-f", "lavfi", "-i",
            "anullsrc=r=48000:d=6", "-itsoffset", "1.825", "-f", "lavfi", "-i",
            r"aevalsrc=if(eq(n\,216000)\,0.9\,0):s=48000:d=5.625",
            "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264",
            "-vf", "select='not(eq(n,40))'", "-fps_mode", "passthrough", "-c:a", "pcm_s16le",
            self.source,
        ], check=True)
        self.inputs = []
        self.session = SimpleNamespace(config=CFG, device="cpu", load=lambda: (self, .04))
        self.args = SimpleNamespace(plan=None, episode="clip", output=self.root / "transcript.json",
                                    start=0, duration=None, audio_track=1, shift_windows=False, ffmpeg=None)

    def recognize(self, pcm, *, sample_rate):
        self.inputs.append(pcm)
        return SimpleNamespace(tokens=["word"], timestamps=[int(pcm.argmax()) / sample_rate])

    def transcribe(self):
        return save_transcript(self.args, self.source, session=self.session)

    def plan(self):
        self.args.plan = self.root / "plan.json"
        keep = [{"in": 4.5, "out": 4.8}, {"in": 5.85, "out": 6}]
        self.args.plan.write_text(json.dumps({"episodes": [{"id": "clip", "keep": keep}]}))
        return keep

    def test_selected_track_offset_once_and_only_known_tail_is_silent(self):
        doc = self.transcribe()
        self.assertEqual(doc["ranges"], [{"in": 0, "out": 6}])
        self.assertEqual(doc["segments"][0]["start"], 4.625)
        self.assertEqual(len(self.inputs[0]), 6 * RATE)
        self.assertFalse(self.inputs[0][-RATE // 4:].any())
        self.args.start, self.args.duration, self.args.shift_windows = 4.5, 2, True
        doc = self.transcribe()
        self.assertEqual(doc["ranges"], [{"in": 4.5, "out": 6}])
        self.assertEqual(doc["segments"][0]["start"], 4.625)

    def test_retained_ranges_keep_silent_tail_without_covering_the_gap(self):
        keep = self.plan()
        doc = self.transcribe()
        self.assertEqual(doc["ranges"], keep)
        self.assertEqual([seg["start"] for seg in doc["segments"]], [4.625])

    def test_unknown_duration_and_short_decode_do_not_grant_coverage(self):
        data = json.loads(subprocess.check_output([CFG["ffprobe"], "-v", "error", "-show_streams",
                                                  "-show_format", "-of", "json", self.source]))
        track = data["streams"][2]
        track.pop("duration_ts")
        # If the offset were ignored, 5.75 s decoded would look sufficient even
        # for the second case. Its declared end is actually at 5.875 s.
        for duration in ("N/A", "5.75"):
            track["duration"] = duration
            with self.subTest(duration=duration), patch("subprocess.check_output", return_value=json.dumps(data)):
                self.args.plan = None
                self.assertEqual(self.transcribe()["ranges"], [{"in": 0, "out": 5.75}])
                self.plan()
                with self.assertRaisesRegex(ValueError, "retained"):
                    self.transcribe()
