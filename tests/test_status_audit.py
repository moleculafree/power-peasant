import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_audit as sa
from raw_log import RawJournal
from test_protocol import make_frame


class StatusAuditTest(unittest.TestCase):
    def _journal(self, tmp: str) -> Path:
        root = Path(tmp)
        raw = RawJournal(root / "raw")
        self.assertTrue(raw.append("battery", 1000.0, "pq", make_frame(
            bms_state=0, full_charge=4, current_ma=0,
            status_raw=b"\x48\x00\x00\x00")))
        self.assertTrue(raw.append("battery", 1001.0, "pq", make_frame(
            bms_state=2, current_ma=-1500, status_raw=b"\x00\x00\x00\x00")))
        # Other protocols/frames must be ignored.
        self.assertTrue(raw.append("battery", 1002.0, "jbd", make_frame()))
        raw2 = root / "ignored.bin"
        raw2.write_bytes(b"not a journal")
        return root

    def test_groups_by_status_block_and_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = sa.audit_paths([self._journal(tmp)])
        self.assertEqual(summary["frames"], 2)
        self.assertEqual(summary["files"], 2)
        self.assertEqual(sorted(summary["statuses"]), ["00000000", "48000000"])
        off = summary["statuses"]["48000000"]
        self.assertTrue(off["discharge_switch_off"])
        self.assertEqual(off["count"], 1)
        self.assertEqual(off["bms_state"], {"idle": 1})
        self.assertEqual(off["full_charge"], {"true": 1})
        self.assertEqual(off["current_a"], [0.0, 0.0])
        normal = summary["statuses"]["00000000"]
        self.assertFalse(normal["discharge_switch_off"])
        self.assertEqual(normal["bms_state"], {"discharging": 1})

    def test_text_and_json_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._journal(tmp)
            text = sa.format_text(sa.audit_paths([str(root)]))
            self.assertIn("48000000", text)
            self.assertIn("switch_off=true", text)
            self.assertIn("PQ frames: 2", text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(sa.main([str(root / "raw"), "--json"]), 0)
            self.assertIn('"48000000"', out.getvalue())

    def test_missing_path_returns_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(sa.main(["definitely-missing-raw-dir"]), 2)


if __name__ == "__main__":
    unittest.main()
