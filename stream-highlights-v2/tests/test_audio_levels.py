"""Audio peaks and safe local report publication."""
import sys
import unittest
import tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'stream-core'))

class LocalLevels(unittest.TestCase):
    def test_short_loud_peak_is_detected_even_if_window_rms_is_low(self):
        from stream_core.measure import audio_events

        measures = [(6.0, 6.125, -55.0, -50.0), (6.125, 6.25, -35.0, -3.0), (6.25, 6.375, -55.0, -50.0)]
        spikes = audio_events(measures)
        self.assertEqual([(e["start"], e["evidence"]["peak_dbfs"]) for e in spikes], [(6.125, -3.0)])


class ReportPublication(unittest.TestCase):
    def test_publisher_does_not_replace_a_target_created_after_cli_validation(self):
        from stream_core.measure import save_report

        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch) / "late-target.json"
            output.write_bytes(b"Another publisher's content")
            with self.assertRaises(FileExistsError):
                save_report(output, {"timeline": []})
            self.assertEqual(output.read_bytes(), b"Another publisher's content")
            self.assertEqual(list(Path(scratch).iterdir()), [output])


if __name__ == "__main__":
    unittest.main()
