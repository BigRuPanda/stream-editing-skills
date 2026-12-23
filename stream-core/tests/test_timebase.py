import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

K = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(K))
S = K.parent / 'stream-shorts-v2' / 'scripts'
L = K.parent / 'stream-highlights-v2' / 'scripts'
CONFIG = S / 'asr-local.json'
CFG = json.loads(CONFIG.read_text(encoding='utf-8-sig'))


from fractions import Fraction


class Timeline(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.path=self.root/'запись.mp4'
        subprocess.run([CFG['ffmpeg'],'-loglevel','error','-f','lavfi','-i',
                        "aevalsrc=if(eq(n\\,48000)\\,0.7\\,0):s=48000:d=2",'-itsoffset','0.016',
                        '-f','lavfi','-i','testsrc2=s=320x180:r=60:d=2','-map','0:a','-map','1:v',
                        '-c:a','pcm_s16le','-c:v','libx264','-vf',"select='not(eq(n,40))'",
                        '-fps_mode','passthrough','-video_track_timescale','60000',self.path],check=True)

    def test_audio_first(self):
        from stream_core.source import probe,prepare_source
        from array import array
        info=probe(CONFIG,self.path,0)
        self.assertEqual((info['audio_track'],info['video_index']),(0,1))
        self.assertAlmostEqual(info['video_offset'],.016,delta=.001)
        out=prepare_source(info,self.root,Fraction(60))
        pcm=array('h',subprocess.check_output([CFG['ffmpeg'],'-v','error','-i',out['editing_source'],
                     '-map','0:a:0','-ac','1','-f','s16le','-']))
        self.assertEqual(max(range(len(pcm)),key=lambda i:abs(pcm[i])),48000)

    def test_vfr_two_runs(self):
        from stream_core.run import initialize,open_run
        a=initialize(self.root/'a',self.path,CONFIG,'shorts','search',0)
        b=initialize(self.root/'b',self.path,CONFIG,'highlights','edit',0,Fraction(60))
        self.assertFalse(a['requires_cfr'])
        self.assertEqual(b["editing_source"], str(self.path.resolve()))
        self.assertEqual({p.name for p in (self.root/"b").iterdir()}, {"timebase.json", "run.json"})
        self.assertIsNone(a['editing_source'])
        self.assertEqual(b['fps'],'60')
        self.assertNotEqual(a['run_id'],b['run_id'])
        (self.root/'a/run.json').unlink()
        self.assertEqual(open_run(self.root/'b')['run_id'],b['run_id'])

    def test_track_or_file_mismatch(self):
        from stream_core.run import initialize,open_run
        from stream_core.source import probe
        with self.assertRaises(ValueError):
            probe(CONFIG,self.path,1)
        run=self.root/'swapped'
        initialize(run,self.path,CONFIG,'shorts','search',0)
        self.path.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            open_run(run)

    def test_real_offset_and_tail(self):
        from stream_core.source import probe
        from stream_core.time_map import classify_pts, unpack_pts
        pts = [922, 1844, 2823, 3802, 4724, 5703, 8583]
        base = Fraction(1, 57600)
        self.assertEqual(classify_pts(pts[:-1], base, Fraction(60)), "rounded")
        self.assertEqual(classify_pts(pts, base, Fraction(60)), "gap")
        info = probe(CONFIG, self.path, 0)
        self.assertEqual((info["audio_index"], info["video_index"]), (0, 1))
        self.assertEqual(Fraction(info["audio_origin"]), 0)
        self.assertEqual(info["pts_kind"], "gap")
        self.assertEqual(unpack_pts(info)[0], Fraction(info["video_origin"]) / Fraction(info["video_base"]))

    def test_multitrack_keeps_identity(self):
        from unittest.mock import patch
        from stream_core.run import initialize, open_run
        path = self.root / "multi.mkv"
        subprocess.run([CFG["ffmpeg"], "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=25:d=2",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2", "-f", "lavfi", "-i",
                        "sine=r=48000:d=2", "-map", "1:a", "-map", "0:v", "-map", "2:a", "-c:v",
                        "libx264", "-ac", "2", "-c:a", "pcm_s16le", path], check=True)
        run = self.root / "remux"
        with patch.dict("os.environ", STREAM_V2_PROBE_PTS="cfr"):
            m = initialize(run, path, CONFIG, "highlights", "edit", 1)
        self.assertEqual(m["editing_route"], "original")
        self.assertEqual((m["audio_index"], m["analysis_audio_index"], m["analysis_track"]), (2, 2, 1))
        self.assertEqual(open_run(run)["analysis_source"], str(path.resolve()))
        def pcm(source, track):
            return subprocess.check_output([CFG["ffmpeg"], "-v", "error", "-i", source, "-map", f"0:a:{track}",
                                            "-f", "s16le", "-"])
        self.assertEqual(pcm(path, 1), pcm(m["analysis_source"], 1))
        (run / "timebase.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Timebase"):
            open_run(run)


class Presentation(unittest.TestCase):
    def test_grid_and_drift(self):
        from stream_core.time_map import classify_pts, source_ticks
        rate = Fraction(60000, 1001)
        self.assertEqual(classify_pts([0, 2002, 1001, 3003], Fraction(1, 60000), rate), "cfr")
        self.assertEqual(classify_pts([16, 33, 49, 66, 83, 133], Fraction(1, 1000), Fraction(60)), "gap")
        self.assertEqual(classify_pts([i*17 for i in range(20)], Fraction(1, 1000), Fraction(60)), "variable")
        self.assertEqual(classify_pts([0, 16, 33, 62, 67], Fraction(1, 1000), Fraction(60)), "variable")
        for pts in ([], [0, 1, 1], [None, 42]):
            with self.assertRaises(ValueError):
                classify_pts(pts, Fraction(1, 1000), rate)
        m = {"source_frames": 60000, "fps": str(rate)}
        self.assertEqual(source_ticks(m, 60000, rate), 254016000000 * 1001)
        with self.assertRaises(ValueError):
            source_ticks(m, 60001, rate)

    def test_drift_and_missing_pts_still_use_original(self):
        from unittest.mock import patch
        from probes import command
        from stream_core.source import probe
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "drift.mp4"
            command(CFG["ffmpeg"], "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=3",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=3", "-c:v", "libx264",
                    "-c:a", "aac", "-vf", "settb=1/60000,setpts=PTS+if(gte(N\\,100)\\,250\\,0)",
                    "-enc_time_base", "1:60000", "-fps_mode", "passthrough", src)
            with patch.dict("os.environ", STREAM_V2_PROBE_PTS="gap"):
                m = probe(CONFIG, src, 0)
                self.assertEqual(m["pts_kind"], "variable")
                self.assertFalse(m["requires_cfr"])
            metadata = command(CFG["ffprobe"], "-v", "error", "-show_streams", "-show_format", "-of", "json", src)
            with patch("stream_core.source.mp4_pts", side_effect=ValueError), patch(
                    "subprocess.check_output", side_effect=[metadata, b"0\nN/A\n1000\n"]):
                incomplete = probe(CONFIG, src, 0)
                self.assertEqual(incomplete["pts_kind"], "estimated")
                self.assertIsNone(incomplete["pts_digest"])
                self.assertEqual(incomplete["source_frames"], m["source_frames"])

    def test_table_and_packet_clocks_agree(self):
        from unittest.mock import patch
        from probes import command
        from stream_core.source import probe
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "rounded.mp4"
            command(CFG["ffmpeg"], "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=3",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=3", "-c:v", "libx264",
                    "-c:a", "aac", "-video_track_timescale", 1000, src)
            with patch.dict("os.environ", STREAM_V2_PROBE_PTS="gap"):
                with patch("stream_core.source.mp4_pts", side_effect=ValueError):
                    fallback = probe(CONFIG, src, 0)
            with patch.dict("os.environ", STREAM_V2_PROBE_PTS="rounded"):
                m = probe(CONFIG, src, 0)
                self.assertEqual(m["pts_kind"], "rounded")
                self.assertFalse(m["trial_import"])
                self.assertEqual((m["pts_method"], fallback["pts_method"]), ("table", "ffprobe"))
                self.assertEqual(m["pts_digest"], fallback["pts_digest"])
                self.assertEqual(m["source_frames"], 180)

    def test_audio_interior_empty_edit(self):
        from struct import pack, unpack_from
        from unittest.mock import patch
        from probes import command
        from stream_core.source import probe
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "audio-edits.mp4"
            command(CFG["ffmpeg"], "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=3",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=3", "-c:v", "libx264",
                    "-c:a", "aac", "-video_track_timescale", 1000, src)
            # moov follows mdat, so extending the audio elst leaves all media offsets unchanged.
            data = bytearray(src.read_bytes())
            audio = data.rindex(b"soun")
            elst = data.rindex(b"elst", 0, audio)
            self.assertEqual(unpack_from(">II", data, elst+4), (0, 1))
            for tag in (b"moov", b"trak", b"edts", b"elst"):
                start = data.rindex(tag, 0, elst+4)-4
                size, = unpack_from(">I", data, start)
                data[start:start+4] = pack(">I", size+24)
            data[elst+8:elst+24] = (pack(">I", 3) + pack(">IiI", 1000, 1024, 65536)
                                    + pack(">IiI", 100, -1, 65536) + pack(">IiI", 1900, 53824, 65536))
            src.write_bytes(data)
            with patch.dict("os.environ", STREAM_V2_PROBE_PTS="rounded"):
                m = probe(CONFIG, src, 0)
                self.assertFalse(m["requires_cfr"])
                self.assertEqual(m["source"], str(src.resolve()))

    def test_original_and_legacy_project_readback(self):
        from media_fixture import MediaFixture
        from probes import command
        from stream_core.run import initialize
        from stream_core.time_map import picture_at
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fixture = MediaFixture()
            fixture.root = folder
            path = fixture.media(60, variable=True)
            with patch.dict("os.environ", STREAM_V2_PROBE_PTS=""):
                regular = initialize(folder / "regular", path, CONFIG, "shorts", "edit", 0)
            self.assertEqual(regular["editing_route"], "original")
            with patch.dict("os.environ", STREAM_V2_PROBE_PTS="gap"):
                m = initialize(folder / "trial", path, CONFIG, "shorts", "edit", 0)
                self.assertEqual(m["editing_route"], "original")
                self.assertEqual(m["source_frames"], 480)
                self.assertEqual([picture_at(m, i) for i in (39, 40, 41)], [39, 39, 40])
                with self.assertRaises(ValueError):
                    picture_at(m, 480)
                command(CFG["ffmpeg"], "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=8",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=8", "-vf", "select='not(eq(n,90))'",
                        "-fps_mode", "passthrough", "-c:v", "libx264", "-c:a", "aac", folder / "shifted.mp4")
                for scripts in (S, L):
                    command(sys.executable, "-B", "-c", """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from media_export import MediaTools
from premiere_project import build_project, verify_project
src=Path(sys.argv[2])
info=MediaTools(*sys.argv[3:]).source_info(src,0)
assert info['frames']==480
timeline=dict(fps='60', width=160, height=90, source_frames=480, audio=dict(channels=2,sample_rate=48000))
import json
run=json.loads((src.parent/'trial'/'run.json').read_text(encoding="utf-8"))
from stream_core.time_map import project_clock
# Keep proving legacy serialized clocks without enabling any trial globally.
info.update(pts_digest=run['pts_digest'], pts_deltas=run['pts_deltas'], video_base=run['video_base'])
timeline["source"]={"clock":project_clock(info, run)}
assert project_clock(info) == timeline["source"]["clock"]
try:
    project_clock(info,dict(run,analysis_pts_digest="0"*64))
except ValueError as e:
    assert "PTS" in str(e)
else:
    raise AssertionError("Mismatched analysis clock accepted")
episode=dict(title='test', frames=4, clips=[{'in':39,'out':43,'at':0}], overlays=[], chapters=[])
out=src.with_suffix('.prproj')
build_project(out,src.parent,timeline,src,src,episode)
original=src.read_bytes()
src.write_bytes((src.parent/"shifted.mp4").read_bytes())
try:
    assert MediaTools(*sys.argv[3:]).source_info(src,0)['frames']==480
    verify_project(out,src.parent,timeline,src,src,episode)
except ValueError as e:
    assert 'PTS' in str(e),e
else:
    raise AssertionError("Moved gap accepted")
finally:
    src.write_bytes(original)
episode['clips'][0].update({'in':40,'out':44})
try:
    verify_project(out,src.parent,timeline,src,src,episode)
except ValueError as e:
    assert 'trim' in str(e),e
else:
    raise AssertionError('Changed source trim accepted')
import gzip
episode['clips'][0].update({'in':39,'out':43})
payload = gzip.decompress(out.read_bytes())
start = payload.index(b"<VideoStream ObjectID")
clock = payload.index(b"<FrameRate>4233600000</FrameRate>", start)
payload = payload[:clock] + payload[clock:].replace(b"4233600000", b"8467200000", 1)
out.write_bytes(gzip.compress(payload))
try:
    verify_project(out,src.parent,timeline,src,src,episode)
except ValueError as e:
    assert 'clock' in str(e),e
else:
    raise AssertionError('Changed media clock accepted')
""", scripts, path, CFG["ffmpeg"], CFG["ffprobe"])
