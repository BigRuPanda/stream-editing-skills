from test_agent_context import ContextCase
from unittest.mock import patch
from types import SimpleNamespace
class Levels(ContextCase):
    def test_measure(self):
        from stream_core.levels import measure_levels
        log='t: 1.25 M: -20 FTPK: 0.5 0.4 dBFS\n48000 Hz\nNumber of samples: 96000\nPeak level dB: -0.3\nRMS level dB: -24\nSummary:\n I: -19.6 LUFS\n LRA: 6 LU\n Peak: 0.5 dBFS'
        with patch('subprocess.run',return_value=SimpleNamespace(stderr=log)) as run:
            a,b=measure_levels({'ffmpeg':'mock'},self.src,0,[(30,33),(40,42)])
            self.assertEqual((a['sample_dbfs'],a['true_dbtp'],a['integrated_lufs']),(-.3,.5,-19.6))
            self.assertEqual(a['peak_times'],[31.25])
            self.assertEqual(a['end'],32)
            self.assertEqual(run.call_count,2)
