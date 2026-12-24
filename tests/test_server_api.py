import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from music_id.audio import save_wav
from music_id.capture import AudioCaptureBuffer, compute_spectrum_bands
from music_id.config import FINGERPRINT
from music_id.index_db import FingerprintIndex
from music_id.live_query import LiveMatchOutcome, LiveProgress
from music_id.matcher import MatchCandidate, MatchDebugInfo, MatchResult
from music_id.server.app import create_app
from music_id.server.manager import AppStateManager
from music_id.server.store import (
    DesktopStateStore,
    choose_dropped_directory,
    choose_dropped_query_file,
    parse_track_metadata,
)
from music_id.service import list_indexed_songs


class BackendEnhancementTests(unittest.TestCase):
    def test_recent_samples_returns_tail_and_decays_when_stale(self):
        clock_now = [0.0]
        buf = AudioCaptureBuffer(sample_rate=1000, max_duration_s=10.0, clock=lambda: clock_now[0])
        buf.append(np.arange(0, 600, dtype=np.float32))
        clock_now[0] = 0.1
        buf.append(np.arange(600, 1200, dtype=np.float32))

        tail = buf.recent_samples(500)
        self.assertEqual(tail.size, 500)
        self.assertEqual(float(tail[0]), 700.0)
        self.assertEqual(float(tail[-1]), 1199.0)

        clock_now[0] = 0.6
        self.assertEqual(buf.recent_samples(500).size, 0)

    def test_compute_spectrum_bands_silence_and_sine_peak(self):
        silence = np.zeros(2048, dtype=np.float32)
        bands_zero = compute_spectrum_bands(silence, 11025, num_bands=40)
        self.assertEqual(len(bands_zero), 40)
        self.assertTrue(all(v == 0.0 for v in bands_zero))

        sr = 11025
        t = np.arange(2048, dtype=np.float32) / sr
        tone = 0.8 * np.sin(2.0 * np.pi * 1000.0 * t)
        bands_tone = compute_spectrum_bands(tone, sr, num_bands=40)
        self.assertEqual(len(bands_tone), 40)
        self.assertGreater(max(bands_tone), 0.7)
        peak_idx = bands_tone.index(max(bands_tone))
        self.assertTrue(12 <= peak_idx <= 32, f"unexpected peak band index {peak_idx}")

    def test_compute_spectrum_bands_auto_gain_lifts_low_volume_loopback(self):
        sr = 11025
        t = np.arange(2048, dtype=np.float32) / sr
        quiet_tone = 0.0006 * np.sin(2.0 * np.pi * 1000.0 * t)
        bands_lifted = compute_spectrum_bands(quiet_tone, sr, num_bands=40, auto_gain=True)
        self.assertEqual(len(bands_lifted), 40)
        self.assertGreater(max(bands_lifted), 0.3)

        silence = np.zeros(2048, dtype=np.float32)
        self.assertTrue(all(v == 0.0 for v in compute_spectrum_bands(silence, sr, num_bands=40, auto_gain=True)))
        tiny_noise = 1e-7 * np.sin(2.0 * np.pi * 1000.0 * t)
        self.assertTrue(all(v == 0.0 for v in compute_spectrum_bands(tiny_noise, sr, num_bands=40, auto_gain=True)))

    def test_live_progress_spectrum_default_is_backward_compatible(self):
        prog = LiveProgress("listening", "ok", 1.0, 10.0, -20.0, 1)
        self.assertEqual(prog.spectrum_bands, ())

    def test_list_songs_and_list_indexed_songs_search_sort_paginate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / ".fingerprint_index" / "index.db"
            idx = FingerprintIndex(db_path, mode="build")
            try:
                idx.add_song_result_batch(
                    [
                        {"path": str(root / "周杰伦 - 稻香.mp3"), "file_size": 1000, "mtime": 1.0, "duration": 223.0, "fingerprints": [(1, 1), (2, 2)]},
                        {"path": str(root / "五月天 - 倔强.flac"), "file_size": 5000, "mtime": 1.0, "duration": 260.0, "fingerprints": [(1, 1), (2, 2), (3, 3), (4, 4)]},
                        {"path": str(root / "周杰伦 - 七里香.mp3"), "file_size": 2000, "mtime": 1.0, "duration": 299.0, "fingerprints": [(1, 1), (2, 2), (3, 3)]},
                    ]
                )
            finally:
                idx.close()

            rows, total = list_indexed_songs(root, search="周杰伦", sort_by="duration", descending=True)
            self.assertEqual(total, 2)
            self.assertIn("七里香", rows[0]["path"])
            self.assertIn("稻香", rows[1]["path"])

            rows_p, total_p = list_indexed_songs(root, sort_by="fingerprint_count", descending=True, limit=1, offset=0)
            self.assertEqual(total_p, 3)
            self.assertIn("倔强", rows_p[0]["path"])


class DesktopServerApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)
        self.state_file = self.tmp_dir / "ui_state.json"
        self.manager = AppStateManager(state_path=self.state_file)
        self.app = create_app(self.manager)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.manager.shutdown()

    def test_health_state_and_preferences_round_trip(self):
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"ok": True})

        snap = self.client.get("/api/state").json()
        self.assertEqual(snap["preferences"]["theme"], "system")
        self.assertEqual(snap["preferences"]["accent"], "rose")

        patched = self.client.patch(
            "/api/preferences",
            json={"theme": "dark", "accent": "blue", "sidebar_collapsed": True, "auto_query_on_drop": False},
        )
        self.assertEqual(patched.status_code, 200)
        reloaded = AppStateManager(state_path=self.state_file)
        self.addCleanup(reloaded.shutdown)
        self.assertEqual(reloaded.store.data.theme, "dark")
        self.assertEqual(reloaded.store.data.accent, "blue")
        self.assertTrue(reloaded.store.data.sidebar_collapsed)
        self.assertFalse(reloaded.store.data.auto_query_on_drop)

    def test_state_store_history_cap_and_metadata_parsing(self):
        store = DesktopStateStore(self.tmp_dir / "cap_state.json")
        store.remember_library("D:/Music/A")
        store.remember_library("D:/Music/B")
        for i in range(25):
            store.record_match(
                path=f"D:/Music/Artist - Song {i}.mp3",
                score=50.0 + i,
                confidence="high",
                offset_seconds=float(i),
                mode="live" if i % 2 == 0 else "file",
            )
        reloaded = DesktopStateStore(self.tmp_dir / "cap_state.json")
        self.assertEqual(reloaded.data.recent_libraries[:2], ["D:/Music/B", "D:/Music/A"])
        self.assertEqual(len(reloaded.data.recent_matches), 20)

        meta = parse_track_metadata("D:/Pop/周杰伦 - 稻香.flac", include_disk_size=False)
        self.assertEqual(meta.title, "稻香")
        self.assertIn("周杰伦", meta.artist_or_folder)
        self.assertEqual(meta.ext_badge, "FLAC")

    def test_settings_schema_exposes_live_tuning_and_hides_pipeline_constants(self):
        snap = self.client.get("/api/state").json()
        labels = {item["label"] for group in snap["settings"]["groups"] for item in group["items"]}
        for expected in (
            "并行处理进程数",
            "模糊探测邻域范围 (查询侧)",
            "返回结果数量",
            "首次匹配时长 (s)",
            "单次录制超时 (s)",
            "静音门限 (dBFS)",
        ):
            self.assertIn(expected, labels)
        for hidden in ("强制单声道", "哈希模数", "索引目录名", "音频采样率", "启用调试模式", "AudioConfig"):
            self.assertNotIn(hidden, labels)

    def test_settings_update_and_preset_validation_with_rollback(self):
        orig = FINGERPRINT.query_neighbor_freq_bins
        try:
            with patch("music_id.server.manager.validate_config"), patch("music_id.server.manager.save_config") as save:
                r = self.client.post("/api/settings/preset", json={"key": "noisy"})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(FINGERPRINT.query_neighbor_freq_bins, 2)
                save.assert_called_once()

                bad = self.client.post(
                    "/api/settings/update",
                    json={"key": "query_neighbor_freq_bins", "value": "not-a-number"},
                )
                self.assertEqual(bad.status_code, 400)
                self.assertEqual(FINGERPRINT.query_neighbor_freq_bins, 2)
        finally:
            FINGERPRINT.query_neighbor_freq_bins = orig

    def test_media_audio_supports_byte_range_and_blocks_non_media_files(self):
        wav_path = self.tmp_dir / "tone.wav"
        samples = np.sin(np.linspace(0, 40, 4410)).astype(np.float32) * 0.2
        save_wav(wav_path, samples, 44100)

        full = self.client.get("/api/media/audio", params={"path": str(wav_path)})
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.headers.get("accept-ranges"), "bytes")
        total_len = len(full.content)
        self.assertGreater(total_len, 1000)

        partial = self.client.get(
            "/api/media/audio",
            params={"path": str(wav_path)},
            headers={"Range": "bytes=0-127"},
        )
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(len(partial.content), 128)
        self.assertEqual(partial.headers.get("content-range"), f"bytes 0-127/{total_len}")

        secret = self.tmp_dir / "notes.txt"
        secret.write_text("nope", encoding="utf-8")
        blocked = self.client.get("/api/media/audio", params={"path": str(secret)})
        self.assertEqual(blocked.status_code, 403)

    def test_live_preview_wav_lifecycle_and_export(self):
        cand = MatchCandidate(1, "song_a.wav", 42.0, 35, 35, 0.4, 0.9, 100, 12.5, 30, "high", True)
        outcome = LiveMatchOutcome(
            status="high_match",
            result=MatchResult(cand, [cand], 100, MatchDebugInfo(20, 100, 80, 1, [])),
            match_source="early_stop_strong",
            reason="ok",
            recorded_duration_s=4.5,
            probe_count=2,
            raw_audio=np.sin(np.linspace(0, 20, 4410)).astype(np.float32) * 0.2,
            sample_rate=44100,
            device_name="Speakers",
            source="loopback",
        )
        self.manager.live_outcome_obj = outcome

        stream = self.client.get("/api/media/live-preview")
        self.assertEqual(stream.status_code, 200)
        preview_path = self.manager._live_preview_wav
        self.assertIsNotNone(preview_path)
        self.assertTrue(preview_path.is_file())

        export_target = self.tmp_dir / "saved.wav"
        exported = self.client.post("/api/recognize/live/export", json={"path": str(export_target)})
        self.assertEqual(exported.status_code, 200)
        self.assertTrue(export_target.is_file())

        self.manager.shutdown()
        self.assertFalse(preview_path.exists())

    def test_live_preview_wav_normalizes_quiet_loopback_audio(self):
        import soundfile as sf

        quiet_audio = np.sin(np.linspace(0, 20, 4410)).astype(np.float32) * 0.002
        outcome = LiveMatchOutcome(
            status="no_match",
            result=None,
            match_source="none",
            reason="quiet",
            recorded_duration_s=0.1,
            probe_count=0,
            raw_audio=quiet_audio,
            sample_rate=44100,
            device_name="Speakers [Loopback]",
            source="loopback",
        )
        self.manager.live_outcome_obj = outcome

        stream = self.client.get("/api/media/live-preview")
        self.assertEqual(stream.status_code, 200)
        preview_path = self.manager._live_preview_wav
        self.assertIsNotNone(preview_path)
        self.assertTrue(preview_path.is_file())

        data, _sr = sf.read(str(preview_path))
        self.assertGreater(float(np.max(np.abs(data))), 0.5)

        self.manager.shutdown()
        self.assertFalse(preview_path.exists())

    def test_websocket_delivers_initial_state_and_log_broadcasts(self):
        with self.client.websocket_connect("/api/ws") as ws:
            first = ws.receive_json()
            self.assertEqual(first["type"], "state")
            self.assertIn("preferences", first["payload"])
            ws.send_text("ping")
            self.assertEqual(ws.receive_text(), "pong")

    def test_spa_index_is_served_from_frontend_dist(self):
        self.client.patch("/api/preferences", json={"theme": "dark", "accent": "indigo"})
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Music-ID", res.text)
        self.assertIn("window.__MUSIC_ID_BOOT__", res.text)
        self.assertIn('"accent": "indigo"', res.text)
        self.assertIn('"is_dark": true', res.text)

    def test_favicon_svg_is_served_from_frontend_dist(self):
        res = self.client.get("/favicon.svg")
        self.assertEqual(res.status_code, 200)
        self.assertIn("<svg", res.text)
        self.assertIn("M2 13a2 2 0 0 0 2-2V7", res.text)

    def test_drop_helpers_pick_supported_file_and_directory(self):
        txt = self.tmp_dir / "readme.txt"
        txt.write_text("hi", encoding="utf-8")
        audio = self.tmp_dir / "clip.flac"
        audio.write_bytes(b"fLaC")
        sub = self.tmp_dir / "songs"
        sub.mkdir()
        self.assertEqual(choose_dropped_query_file([str(sub), str(txt), str(audio)]), audio)
        self.assertEqual(choose_dropped_directory([str(txt), str(sub)]), sub)


class DesktopShellHardeningTests(unittest.TestCase):
    def test_webview_recovery_policy_backoff_generation_and_healthy_reset(self):
        from music_id.desktop import WebViewRecoveryPolicy

        now = [100.0]
        policy = WebViewRecoveryPolicy(max_consecutive_failures=3, healthy_reset_s=15.0, clock=lambda: now[0])
        self.assertEqual(policy.generation, 0)
        self.assertTrue(policy.is_current(0))

        # First failure schedules recovery with 0.25s backoff and suppresses duplicate requests while recovering
        allowed, delay, attempt = policy.request_recovery()
        self.assertTrue(allowed)
        self.assertAlmostEqual(delay, 0.25)
        self.assertEqual(attempt, 1)
        self.assertEqual(policy.request_recovery()[0], False)

        gen1 = policy.begin_recreate()
        self.assertEqual(gen1, 1)
        self.assertFalse(policy.is_current(0))
        self.assertTrue(policy.is_current(1))
        policy.finish_recreate()
        policy.mark_loaded(1)
        self.assertTrue(policy.is_loaded_for(1))

        # Failure within healthy window increments attempt; after healthy_reset_s it resets to 1
        now[0] += 5.0
        allowed2, delay2, attempt2 = policy.request_recovery()
        self.assertTrue(allowed2)
        self.assertEqual(attempt2, 2)
        self.assertAlmostEqual(delay2, 0.5)
        gen2 = policy.begin_recreate()
        self.assertEqual(gen2, 2)
        policy.finish_recreate()
        policy.mark_loaded(2)

        now[0] += 20.0
        allowed3, delay3, attempt3 = policy.request_recovery()
        self.assertTrue(allowed3)
        self.assertEqual(attempt3, 1)
        self.assertAlmostEqual(delay3, 0.25)
        policy.finish_recreate()

        # Closing immediately blocks further recoveries
        policy.mark_closed()
        self.assertFalse(policy.is_current(2))
        self.assertFalse(policy.request_recovery()[0])
        self.assertIsNone(policy.begin_recreate())

    def test_resolve_webview_storage_dir_uses_persistent_folder(self):
        from music_id.desktop import _resolve_webview_storage_dir

        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}, clear=False):
                cache_dir = _resolve_webview_storage_dir()
                self.assertTrue(cache_dir.is_dir())
                self.assertEqual(cache_dir.name, "webview2_cache")

    def test_app_icon_ico_exists_and_contains_required_sizes(self):
        from PIL import Image

        from music_id.desktop import APP_ICON_PATH

        self.assertTrue(APP_ICON_PATH.is_file(), f"Missing icon file: {APP_ICON_PATH}")
        with Image.open(APP_ICON_PATH) as im:
            sizes = im.info.get("sizes", set())
        for dim in (16, 32, 48, 256):
            self.assertIn((dim, dim), sizes)


if __name__ == "__main__":
    unittest.main()
