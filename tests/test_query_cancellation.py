import unittest
from threading import Event
from unittest.mock import patch

import numpy as np

from music_id.fingerprint import FingerprintExtractionStats
from music_id.service import QueryError, query_library


class FakeIndex:
    def close(self):
        self.closed = True


class QueryCancellationTests(unittest.TestCase):
    def test_cancel_event_reaches_fingerprint_extraction(self):
        stop_event = Event()
        fake_index = FakeIndex()
        fake_index.closed = False

        def cancel_during_extraction(y, sr, stop_event=None, progress_callback=None):
            self.assertIs(stop_event, expected_event)
            stop_event.set()
            return [], [], FingerprintExtractionStats(0, 0, 0, 0)

        expected_event = stop_event
        with patch("music_id.service.ensure_index_exists", return_value="unused.db"), patch(
            "music_id.service.FingerprintIndex", return_value=fake_index
        ), patch("music_id.service.load_audio", return_value=(np.ones(40000, dtype=np.float32), 11025)), patch(
            "music_id.service.extract_fingerprints", side_effect=cancel_during_extraction
        ):
            with self.assertRaisesRegex(QueryError, "任务已停止"):
                query_library(
                    library_dir=".",
                    query_file=__file__,
                    progress_callback=None,
                    stop_event=stop_event,
                )

        self.assertTrue(fake_index.closed)

    def test_cancel_event_during_matching_raises_query_error(self):
        from music_id.fingerprint import Fingerprint

        stop_event = Event()
        fake_index = FakeIndex()
        fake_index.closed = False
        sample_fps = [Fingerprint(1, 0, 1, 1, 1)]

        def cancel_during_match(**kwargs):
            self.assertIs(kwargs["stop_event"], stop_event)
            stop_event.set()
            return None

        with patch("music_id.service.ensure_index_exists", return_value="unused.db"), patch(
            "music_id.service.FingerprintIndex", return_value=fake_index
        ), patch("music_id.service.load_audio", return_value=(np.ones(40000, dtype=np.float32), 11025)), patch(
            "music_id.service.extract_fingerprints",
            return_value=([], sample_fps, FingerprintExtractionStats(1, 1, 10, 10)),
        ), patch("music_id.service.match_query", side_effect=cancel_during_match):
            with self.assertRaisesRegex(QueryError, "任务已停止"):
                query_library(
                    library_dir=".",
                    query_file=__file__,
                    progress_callback=None,
                    stop_event=stop_event,
                )

        self.assertTrue(fake_index.closed)


if __name__ == "__main__":
    unittest.main()
