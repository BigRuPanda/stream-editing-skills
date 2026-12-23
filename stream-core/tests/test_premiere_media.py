"""Verify that Premiere keeps a variable-rate original on a different editing grid."""
from pathlib import Path
import subprocess
import sys

from media_fixture import MediaFixture


ROOT = Path(__file__).resolve().parents[2]


class OriginalMovie(MediaFixture):
    def test_native_rate_and_full_source(self):
        source = self.media(30, variable=True)
        # Isolate the same-named adapter modules and their bundled dependencies.
        for kind in ("shorts", "highlights"):
            scripts = ROOT / f"stream-{kind}-v2" / "scripts"
            subprocess.run([sys.executable, "-B", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import premiere_project as pp
src = Path(sys.argv[2])
timeline = dict(fps="60", width=160, height=90, source_frames=480,
                audio=dict(channels=2, sample_rate=48000))
probe = pp.movie_probe(src, timeline, True)
assert probe.frame_rate == pp.frame_ticks(30) and probe.duration == 8 * pp.TICKS_PER_SECOND
episode = dict(title="test", frames=8, clips=[{"in": 77, "out": 81, "at": 0},
                                             {"in": 476, "out": 480, "at": 4}],
               chapters=[], overlays=[])
out = src.with_suffix(".prproj")
pp.build_project(out, src.parent, timeline, src, src, episode)
try:
    pp.verify_project(out, src.parent, dict(timeline, source_frames=481), src, src, episode)
except ValueError as exc:
    assert "metadata" in str(exc), exc
else:
    raise AssertionError("Wrong source duration was accepted")
""", scripts, source], check=True)
