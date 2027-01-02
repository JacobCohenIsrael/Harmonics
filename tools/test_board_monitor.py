"""Offline tests for automatic reads, retry limits, ownership and cancellation."""
from pathlib import Path
import tempfile
from unittest import TestCase, mock

import board_monitor as monitor
import trello_read as reader
from board_connections import ReadError, TemporaryReadError


class MonitorTest(TestCase):
    def drive(self, values):
        results, delays = [], []
        stop = mock.Mock()
        stop.exists.side_effect = lambda: len(delays) == len(values)
        with mock.patch.object(monitor, "wait", side_effect=lambda _, n: delays.append(n)), mock.patch("builtins.print"):
            monitor.watch("mcp", mock.Mock(side_effect=values), results.append, stop)
        return results, delays

    def test_unchanged_add_move_archive(self):
        initial = {"cards": []}
        added = {"cards": [{"id": 1, "list": "Backlog"}]}
        moved = {"cards": [{"id": 1, "list": "Ready"}]}
        results, delays = self.drive([initial, initial, added, moved, initial])
        self.assertEqual(delays, [30] * 5)
        self.assertEqual([r["monitor"]["changes"] for r in results], [0, 0, 1, 2, 3])
        self.assertEqual(results[-1]["monitor"]["reads"], 5)
        self.assertNotIn("monitor", initial)

    def test_transient_failures_back_off_then_reset_and_keep_last_good_baseline(self):
        results, delays = self.drive([{"cards": []}] + [TemporaryReadError()] * 5 + [{"cards": [1]}])
        self.assertEqual(delays, [30, 60, 120, 240, 300, 300, 30])
        self.assertEqual(results[-1]["monitor"], {"connection": "mcp", "reads": 2, "changes": 1, "interval": 30})

    def test_scope_change_stops_before_fetch(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(Path, "home", return_value=Path(home)), \
                mock.patch.object(reader, "running_scope", side_effect=[("a"*24, "b"*24), ("c"*24, "b"*24)]), \
                mock.patch("sys.argv", ["reader", "--connection", "mcp", "--watch"]), \
                mock.patch.dict("os.environ", {}, clear=True), mock.patch.object(reader, "fetch") as fetch:
            with self.assertRaises(ReadError):
                reader.main()
            fetch.assert_not_called()

    def test_fatal_errors_and_stop_during_read_do_not_publish(self):
        with self.assertRaises(ReadError):
            self.drive([ReadError("denied")])
        stop, send = mock.Mock(), mock.Mock()
        stop.exists.side_effect = [False, True]
        monitor.watch("mcp", lambda: {"cards": []}, send, stop)
        send.assert_not_called()

    def test_duplicate_lock_rejected_then_can_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            with monitor.exclusive(directory) as stop:
                stop.touch()
                with self.assertRaises(ReadError), monitor.exclusive(directory):
                    self.fail("duplicate reader started")
                self.assertTrue(stop.exists())
            with monitor.exclusive(directory) as stop:
                self.assertFalse(stop.exists())
