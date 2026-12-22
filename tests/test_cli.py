import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np

from music_id.capture import AudioDevice, CaptureError
from music_id.cli import run_cli
from music_id.live_query import LiveMatchOutcome
from music_id.matcher import MatchDebugInfo, MatchResult
from music_id.service import QueryError


def _empty_result() -> MatchResult:
    return MatchResult(
        best=None,
        top_candidates=[],
        query_fingerprint_count=0,
        debug=MatchDebugInfo(
            query_peak_count=0,
            query_fingerprint_count=0,
            query_unique_hash_count=0,
            candidate_count=0,
            candidate_summaries=[],
        ),
    )


def _empty_metadata() -> dict:
    return {
        "song_count": 0,
        "fingerprint_count": 0,
        "processed_files": 0,
        "skipped_files": 0,
        "updated_files": 0,
        "removed_files": 0,
        "failed_files": [],
    }


class CliTests(unittest.TestCase):
    def test_empty_args_prints_help_and_returns_one(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = run_cli([])
        self.assertEqual(code, 1)
        self.assertIn("usage:", stdout.getvalue())

    def test_build_subcommand_invokes_build_library(self):
        stdout = io.StringIO()
        with patch("music_id.cli.build_library", return_value=_empty_metadata()) as build, redirect_stdout(stdout):
            code = run_cli(["build", "-d", "songs/", "--rebuild", "--thread", "2"])
        self.assertEqual(code, 0)
        build.assert_called_once()
        self.assertEqual(build.call_args.args[0], Path("songs/"))
        self.assertTrue(build.call_args.kwargs["rebuild"])
        self.assertEqual(build.call_args.kwargs["thread_count"], 2)
        self.assertIsNotNone(build.call_args.kwargs["stop_event"])

    def test_query_subcommand_invokes_query_library(self):
        stdout = io.StringIO()
        with patch("music_id.cli.query_library", return_value=_empty_result()) as query, redirect_stdout(stdout):
            code = run_cli(["query", "-d", "songs/", "query.mp3", "--no-auto-build", "--thread", "3"])
        self.assertEqual(code, 0)
        query.assert_called_once()
        self.assertEqual(query.call_args.kwargs["library_dir"], Path("songs/"))
        self.assertEqual(query.call_args.kwargs["query_file"], Path("query.mp3"))
        self.assertFalse(query.call_args.kwargs["auto_build"])
        self.assertEqual(query.call_args.kwargs["thread_count"], 3)
        self.assertIn("No confident match found.", stdout.getvalue())

    def test_default_query_mode_parses_directory_and_query_file(self):
        stdout = io.StringIO()
        with patch("music_id.cli.query_library", return_value=_empty_result()) as query, redirect_stdout(stdout):
            code = run_cli(["-d", "songs/", "query.mp3"])
        self.assertEqual(code, 0)
        query.assert_called_once()
        self.assertEqual(query.call_args.kwargs["library_dir"], Path("songs/"))
        self.assertEqual(query.call_args.kwargs["query_file"], Path("query.mp3"))
        self.assertTrue(query.call_args.kwargs["auto_build"])

    def test_default_query_mode_supports_rebuild_and_subcommand_named_directory(self):
        stdout = io.StringIO()
        with patch("music_id.cli.build_library", return_value=_empty_metadata()) as build, patch(
            "music_id.cli.query_library", return_value=_empty_result()
        ) as query, redirect_stdout(stdout):
            code = run_cli(["-d", "build", "--rebuild", "query.mp3"])
        self.assertEqual(code, 0)
        build.assert_called_once()
        self.assertEqual(build.call_args.args[0], Path("build"))
        self.assertTrue(build.call_args.kwargs["rebuild"])
        query.assert_called_once()
        self.assertEqual(query.call_args.kwargs["library_dir"], Path("build"))
        self.assertEqual(query.call_args.kwargs["query_file"], Path("query.mp3"))

    def test_rejects_nonpositive_thread_count(self):
        for argv in (
            ["build", "-d", "songs/", "--thread", "0"],
            ["query", "-d", "songs/", "q.mp3", "--thread", "-1"],
            ["-d", "songs/", "q.mp3", "--thread", "0"],
        ):
            stderr = io.StringIO()
            with self.subTest(argv=argv), redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as ctx:
                    run_cli(argv)
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("must be an integer >= 1", stderr.getvalue())

    def test_errors_are_written_to_stderr(self):
        for exc in (QueryError("bad query"), ValueError("bad config")):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with self.subTest(exc=exc), patch("music_id.cli.query_library", side_effect=exc), redirect_stdout(
                stdout
            ), redirect_stderr(stderr):
                code = run_cli(["-d", "songs/", "q.mp3"])
            self.assertEqual(code, 2)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn(str(exc), stderr.getvalue())

    def test_keyboard_interrupt_sets_stop_event_and_returns_130(self):
        captured = {}

        def interrupt_query(**kwargs):
            captured["stop_event"] = kwargs["stop_event"]
            raise KeyboardInterrupt()

        stderr = io.StringIO()
        with patch("music_id.cli.query_library", side_effect=interrupt_query), redirect_stderr(stderr):
            code = run_cli(["-d", "songs/", "q.mp3"])
        self.assertEqual(code, 130)
        self.assertTrue(captured["stop_event"].is_set())
        self.assertIn("Interrupted.", stderr.getvalue())

    def test_listen_list_devices_prints_loopback_and_mic_sections(self):
        devices = [
            AudioDevice(3, "Speakers [Loopback]", "loopback", 48000, 2, is_default=True),
            AudioDevice(1, "Mic (USB)", "mic", 44100, 1, is_default=True),
        ]
        stdout = io.StringIO()
        with patch("music_id.cli.list_capture_devices", return_value=devices), redirect_stdout(stdout):
            code = run_cli(["listen", "--list-devices"])
        self.assertEqual(code, 0)
        text = stdout.getvalue()
        self.assertIn("Loopback devices:", text)
        self.assertIn("Speakers [Loopback]", text)
        self.assertIn("Microphone devices:", text)
        self.assertIn("Mic (USB)", text)

    def test_listen_default_loopback_invokes_live_query_library(self):
        outcome = LiveMatchOutcome(
            status="no_match",
            result=_empty_result(),
            match_source="timeout_full",
            reason="未找到",
            recorded_duration_s=15.0,
            probe_count=6,
            raw_audio=None,
            sample_rate=48000,
            device_name="Speakers [Loopback]",
            source="loopback",
        )
        stdout = io.StringIO()
        with patch("music_id.cli.live_query_library", return_value=outcome) as live, redirect_stdout(stdout):
            code = run_cli(["listen", "-d", "songs/"])
        self.assertEqual(code, 0)
        live.assert_called_once()
        self.assertEqual(live.call_args.kwargs["library_dir"], Path("songs/"))
        self.assertEqual(live.call_args.kwargs["source"], "loopback")
        self.assertIsNone(live.call_args.kwargs["device"])
        self.assertTrue(live.call_args.kwargs["auto_build"])
        self.assertIsNone(live.call_args.kwargs["max_listen_s"])
        self.assertIn("Live recognition:", stdout.getvalue())

    def test_listen_supports_mic_device_timeout_and_save_wav(self):
        raw = np.zeros(4410, dtype=np.float32)
        outcome = LiveMatchOutcome(
            status="no_match",
            result=_empty_result(),
            match_source="timeout_full",
            reason="未找到",
            recorded_duration_s=12.0,
            probe_count=5,
            raw_audio=raw,
            sample_rate=44100,
            device_name="Mic (USB)",
            source="mic",
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("music_id.cli.live_query_library", return_value=outcome) as live, patch(
            "music_id.cli.save_wav", return_value=Path("out.wav")
        ) as saver, redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_cli(
                [
                    "listen",
                    "-d",
                    "songs/",
                    "--source",
                    "mic",
                    "--device",
                    "USB",
                    "--timeout",
                    "12",
                    "--save-wav",
                    "out.wav",
                    "--no-auto-build",
                    "--thread",
                    "2",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(live.call_args.kwargs["source"], "mic")
        self.assertEqual(live.call_args.kwargs["device"], "USB")
        self.assertEqual(live.call_args.kwargs["max_listen_s"], 12.0)
        self.assertFalse(live.call_args.kwargs["auto_build"])
        self.assertEqual(live.call_args.kwargs["thread_count"], 2)
        saver.assert_called_once_with(Path("out.wav"), raw, 44100)
        self.assertIn("Saved recording to: out.wav", stderr.getvalue())

    def test_listen_requires_directory_unless_listing_devices(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = run_cli(["listen"])
        self.assertEqual(code, 2)
        self.assertIn("--directory is required", stderr.getvalue())

    def test_listen_capture_error_and_keyboard_interrupt(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("music_id.cli.live_query_library", side_effect=CaptureError("no loopback")), redirect_stdout(
            stdout
        ), redirect_stderr(stderr):
            code = run_cli(["listen", "-d", "songs/"])
        self.assertEqual(code, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("no loopback", stderr.getvalue())

        captured = {}

        def interrupt_listen(**kwargs):
            captured["stop_event"] = kwargs["stop_event"]
            raise KeyboardInterrupt()

        stderr = io.StringIO()
        with patch("music_id.cli.live_query_library", side_effect=interrupt_listen), redirect_stderr(stderr):
            code = run_cli(["listen", "-d", "songs/"])
        self.assertEqual(code, 130)
        self.assertTrue(captured["stop_event"].is_set())
        self.assertIn("Interrupted.", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
