from fractions import Fraction
import subprocess
import sys
import wave
from unittest.mock import patch

from media_fixture import CFG, S, MediaFixture
from probes import L
from stream_core.audio import sample_at
from stream_core.pcm import pcm_ranges


class PCMTests(MediaFixture):
    def setUp(self):
        super().setUp()
        self.source = self.root / "source.wav"
        self.data = b"\x00\x20\x00\xe0" * 1602 + b"\xff\x7f\x00\x80" + b"\x00\x10\x00\xf0" * 150000
        with wave.open(str(self.source), "wb") as out:
            out.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            out.writeframes(self.data)
        sys.path.insert(0, str(L))
        try:
            from media_export import MediaTools
        finally:
            sys.path.pop(0)
        self.tools = MediaTools(CFG["ffmpeg"], CFG["ffprobe"])

    def test_pcm_order(self):
        n = len(self.data) // 4
        boundary = sample_at(1, Fraction(30000, 1001))
        ranges = [(n-2, n+7), (0, boundary), (boundary, 3203), (0, boundary), (1599, 1703)]
        with patch("subprocess.Popen", wraps=subprocess.Popen) as launches:
            result = list(pcm_ranges(self.tools, self.source, 0, ranges))
        self.assertEqual(launches.call_count, 1)
        self.assertEqual([i for i, data in result], list(range(len(ranges))))
        parts = [data for i, data in result]
        self.assertEqual(parts, [(self.data + bytes(28))[4*a:4*b] for a, b in ranges])
        self.assertEqual(sum(map(len, parts)), sum(b-a for a, b in ranges)*4)

    def test_aac_other_track(self):
        movie = self.root / "tracks.mp4"
        self.tools.encode("-f", "lavfi", "-i", "anullsrc=d=4", "-f", "lavfi", "-i",
                          "sine=frequency=437:sample_rate=44100:d=4", "-map", "0:a", "-map", "1:a",
                          "-c:a", "aac", movie)
        ref = self.tools.read_pcm(movie, 0, 192000, audio_track=1)
        intervals = [(48003+i*8001, 48003+(i+1)*8001) for i in range(12)]
        with patch("subprocess.Popen", wraps=subprocess.Popen) as launches:
            got = b"".join(data for i, data in pcm_ranges(self.tools, movie, 1, intervals))
        self.assertEqual(launches.call_count, 1)
        self.assertEqual(got, ref[48003*4:intervals[-1][1]*4])

    def test_disjoint_aac_preserves_resampling_phase(self):
        movie = self.root / "resample.mp4"
        self.tools.encode("-f", "lavfi", "-i", "anullsrc=r=48000:d=8", "-f", "lavfi", "-i",
                          "sine=frequency=437:sample_rate=44100:d=8", "-map", "0:a", "-map", "1:a",
                          "-c:a", "aac", movie)
        interval = (288003, 336003)
        ref = self.tools.read_pcm(movie, 0, 384000, audio_track=1)
        alone, = pcm_ranges(self.tools, movie, 1, [interval])
        with patch.object(self.tools, "encode", wraps=self.tools.encode) as decodes:
            _, after_gap = pcm_ranges(self.tools, movie, 1, [(0, 1600), interval])
        self.assertEqual(decodes.call_count, 1)
        self.assertEqual(alone[1], ref[4*interval[0]:4*interval[1]])
        self.assertEqual(after_gap[1], alone[1])

    def test_late_native_aac_independent_of_previous_cut(self):
        movie = self.root / "native.mp4"
        self.tools.encode("-f", "lavfi", "-i", "color=s=64x64:r=1:d=49", "-f", "lavfi", "-i",
                          "sine=frequency=437:sample_rate=48000:d=49", "-ac", "2",
                          "-c:v", "libx264", "-c:a", "aac", movie)
        interval = (46*48000+3, 47*48000+3)
        ref = self.tools.read_pcm(movie, 0, 49*48000)
        with patch.object(self.tools, "encode", wraps=self.tools.encode) as decodes:
            alone, = pcm_ranges(self.tools, movie, 0, [interval])
        args = decodes.call_args.args
        self.assertEqual(float(args[args.index("-ss")+1]), 0)
        _, with_neighbour = pcm_ranges(self.tools, movie, 0, [(44*48000, 45*48000), interval])
        self.assertEqual(alone[1], with_neighbour[1])
        self.assertEqual(alone[1], ref[4*interval[0]:4*interval[1]])

    def test_fades_gain_mute_and_j_cut(self):
        from media_export import render_mix_inputs
        episode = {"frames": 60, "overlays": [], "source_audio": [
            {"in": 0, "out": 36480, "at": 0, "fade_out": 2880},
            {"in": 96000, "out": 144000, "at": 48000, "gain_db": -6}],
            "source_audio_alt": [{"in": 81600, "out": 96000, "at": 33600, "fade_in": 2880}]}
        main, alt = render_mix_inputs(self.tools, self.root, self.root, Fraction(30), self.source, episode, 0)
        a, b = main.read_bytes(), alt.read_bytes()
        self.assertEqual(a[36480*4:48000*4], bytes((48000-36480)*4))
        self.assertEqual(b[:33600*4], bytes(33600*4))
        self.assertEqual(b[36480*4:48000*4], self.data[84480*4:96000*4])
        self.assertEqual(len(b), 48000*4)
        def left(data, at):
            return int.from_bytes(data[4*at:4*at+2], "little", signed=True)
        self.assertAlmostEqual(left(a, 35040), 2048, delta=1)
        self.assertAlmostEqual(left(b, 35040), 2048, delta=1)
        self.assertAlmostEqual(left(a, 48000), 2053, delta=1)

    def test_fractional_frames_and_mute(self):
        from media_export import render_audio_track
        out = self.root / "output.pcm"
        clips = [{"in": 1, "out": 2, "at": 0}, {"in": 0, "out": 1, "at": 2}]
        render_audio_track(self.tools, out, clips, self.root / "cut.pcm", self.root,
                           Fraction(30000, 1001), self.source, 0, "frames", 4805)
        self.assertEqual(out.read_bytes(), self.data[1602*4:3204*4] + bytes(1601*4) + self.data[:1602*4])

    def test_filtered_float_keeps_headroom(self):
        from media_export import render_audio_track, append_audio
        source = self.root / "headroom.wav"
        self.tools.encode("-f", "lavfi", "-i", "aevalsrc=1.5|-1.5:s=48000:d=1",
                          "-c:a", "pcm_f32le", source)
        scratch = self.root / "tmp.pcm"
        out = self.root / "render.pcm"
        ref = self.root / "ref.pcm"
        with ref.open("wb") as track:
            append_audio(self.tools, track, source, scratch, 0, 48000, -6, fade_in=1600)
        clips = [{"in": 0, "out": 48000, "at": 0, "gain_db": -6, "fade_in": 1600}]
        with patch("subprocess.Popen", wraps=subprocess.Popen) as launches:
            render_audio_track(self.tools, out, clips, scratch, self.root, 60, source, 0, "samples")
        self.assertEqual(launches.call_count, 1)
        self.assertEqual(out.read_bytes(), ref.read_bytes())
        clips.append(dict(clips[0], at=48000))
        render_audio_track(self.tools, out, clips, scratch, self.root, 60, source, 0, "samples")
        self.assertEqual(out.read_bytes(), ref.read_bytes() * 2)

    def test_render_memory_bounded(self):
        import tracemalloc
        from media_export import render_audio_track
        out = self.root / "render.pcm"
        length = 60 * 48000
        clips = [{"in": 0, "out": length, "at": 0, "gain_db": -6},
                 {"in": 0, "out": 100, "at": length}]
        tracemalloc.start()
        try:
            render_audio_track(self.tools, out, clips, self.root / "tmp.pcm", self.root,
                               60, self.source, 0, "samples")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(out.stat().st_size, (length+100)*4)
        self.assertLess(peak, 5*1024*1024)

    def test_sparse_late_requests(self):
        late = 60 * 48000
        source = self.root / "sparse.wav"
        with wave.open(str(source), "wb") as out:
            out.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            out.writeframesraw(self.data)
            for _ in range(19):
                out.writeframesraw(self.data)
        intervals = [(late, late+4000), (0, 1600), (late+4000, late+8000)]
        with patch("subprocess.Popen", wraps=subprocess.Popen) as launches:
            result = list(pcm_ranges(self.tools, source, 0, intervals))
        args = [call.args[0] for call in launches.call_args_list if "-ss" in call.args[0]]
        self.assertEqual(len(args), 2)
        self.assertIn(60.0, [float(cmd[cmd.index("-ss")+1]) for cmd in args])
        self.assertEqual(result[0][1] + result[2][1], self.tools.read_pcm(source, 60, 8000))

    def test_short_groups(self):
        subprocess.run([sys.executable, "-B", "-c", """
from pathlib import Path
from types import SimpleNamespace
import sys
sys.path.insert(0, sys.argv[1])
from rendering import prepare_groups
from media_export import MediaTools
source = Path(sys.argv[2])
groups = [dict(media_in=i, media_out=i+2, audio=f'{i}.wav') for i in [3, 1]]
prepare_groups(SimpleNamespace(tools=MediaTools(*sys.argv[3:])), source,
               dict(groups=groups, source=dict(audio_track=0)), source.parent, 'cpu', video=False)
""", S, self.source, CFG["ffmpeg"], CFG["ffprobe"]], check=True)
        for i in [3, 1]:
            with wave.open(str(self.root / f"{i}.wav")) as out:
                self.assertEqual(out.readframes(1601), self.data[i*3200:(i+2)*3200])
