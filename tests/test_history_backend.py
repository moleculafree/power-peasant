"""History backends share one explicit contract."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq
from history_backend import HistoryBackend, MemoryHistoryBackend
from storage import SqliteLogger, SqliteStorage


class HistoryBackendContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_csv_log_satisfies_the_protocol(self):
        self.assertIsInstance(pq.CsvLog(self.root / "a.csv"), HistoryBackend)

    def test_sqlite_logger_satisfies_the_protocol(self):
        store = SqliteStorage(self.root / "history.db")
        self.addCleanup(store.close)
        self.assertIsInstance(SqliteLogger(store, "a"), HistoryBackend)

    def test_memory_backend_round_trips_rows(self):
        backend = MemoryHistoryBackend()
        self.assertIsInstance(backend, HistoryBackend)
        backend.append({"pack_v": 13.0}, 10.0)
        backend.append({"pack_v": 13.1}, 20.0)

        self.assertEqual(backend.bounds(), (10.0, 20.0))
        self.assertEqual([row["ts"] for row in backend.rows(0, 30)], [10.0, 20.0])
        self.assertEqual(backend.last_record()[1], 20.0)

        backend.replace_rows([{"ts": 5.0, "pack_v": 12.9}])
        self.assertEqual(backend.bounds(), (5.0, 5.0))
        self.assertEqual(backend.version(), 3)


if __name__ == "__main__":
    unittest.main()
