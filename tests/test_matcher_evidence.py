import unittest
from unittest.mock import patch

from music_id.config import MATCH
from music_id.fingerprint import Fingerprint, hash_triplet, neighbor_hashes
from music_id.matcher import match_query


class FakeIndex:
    def __init__(self, hits, song_paths):
        self.hits = hits
        self.song_paths = song_paths
        self.queried_hashes = []

    def query_hashes(self, hash_values):
        values = list(hash_values)
        self.queried_hashes.append(values)
        allowed = set(values)
        return [hit for hit in self.hits if hit[0] in allowed]

    def get_song_info_map(self):
        return {
            song_id: {"path": path, "duration": 100.0, "fingerprint_count": 100}
            for song_id, path in self.song_paths.items()
        }


def fp(freq1, freq2, dt, anchor):
    return Fingerprint(
        hash_value=hash_triplet(freq1, freq2, dt),
        anchor_time=anchor,
        freq1_bin=freq1,
        freq2_bin=freq2,
        delta_t_bin=dt,
    )


class MatcherEvidenceTests(unittest.TestCase):
    def test_one_fuzzy_database_hit_cannot_support_two_canonical_hashes(self):
        query = [fp(10, 10, 5, 0), fp(12, 10, 5, 20)]
        shared_probe = hash_triplet(11, 10, 5)
        self.assertIn(shared_probe, neighbor_hashes(10, 10, 5, 1))
        self.assertIn(shared_probe, neighbor_hashes(12, 10, 5, 1))
        index = FakeIndex([(shared_probe, 7, 100)], {7: "ambiguous.wav"})

        with patch.object(MATCH, "min_confident_score", 0.0), patch.object(
            MATCH, "min_confident_matched_hashes", 1
        ), patch.object(MATCH, "min_confident_coverage_ratio", 0.0), patch.object(
            MATCH, "min_confident_offset_ratio", 0.0
        ):
            result = match_query(query, index, sample_rate=11025, hop_length=256, neighbor_freq_bins=1)

        self.assertIsNone(result.best)
        self.assertEqual(result.top_candidates, [])
        self.assertEqual(result.debug.candidate_count, 0)

    def test_repeated_hash_occurrences_do_not_create_cartesian_vote_weight(self):
        repeated_hash = fp(10, 10, 5, 0)
        query = [repeated_hash, fp(10, 10, 5, 0), fp(10, 10, 5, 100)]
        index = FakeIndex(
            [
                (repeated_hash.hash_value, 1, 1000),
                (repeated_hash.hash_value, 1, 1100),
                (repeated_hash.hash_value, 1, 1100),
            ],
            {1: "repeated.wav"},
        )
        with patch.object(MATCH, "min_confident_matched_hashes", 100):
            result = match_query(query, index, sample_rate=11025, hop_length=256)

        candidate = result.top_candidates[0]
        self.assertEqual(candidate.matched_hashes, 1)
        self.assertEqual(candidate.unique_matched_hashes, 1)
        self.assertEqual(candidate.best_offset_votes, 1)
        self.assertEqual(candidate.coverage_ratio, 1.0)

    def test_best_match_is_a_confident_candidate_even_if_lower_scoring(self):
        weak = fp(10, 10, 5, 0)
        strong = fp(20, 20, 5, 0)
        query = [weak, strong]
        index = FakeIndex(
            [
                (weak.hash_value, 1, 100),
                (strong.hash_value, 2, 100),
                (strong.hash_value, 2, 200),
            ],
            {1: "higher-raw-score.wav", 2: "confident.wav"},
        )
        with patch.object(MATCH, "min_confident_score", 0.0), patch.object(
            MATCH, "min_confident_matched_hashes", 1
        ), patch.object(MATCH, "min_confident_coverage_ratio", 0.5), patch.object(
            MATCH, "min_confident_offset_ratio", 0.75
        ), patch.object(MATCH, "score_offset_weight", 10.0), patch.object(
            MATCH, "score_hash_weight", 0.0
        ), patch.object(MATCH, "score_coverage_weight", 0.0), patch.object(
            MATCH, "score_concentration_weight", 0.0
        ):
            result = match_query(query, index, sample_rate=11025, hop_length=256)

        self.assertIsNotNone(result.best)
        self.assertEqual(result.best.path, "confident.wav")
        self.assertTrue(result.best.confident)

    def test_unconfident_candidates_do_not_become_best_match(self):
        query = [fp(10, 10, 5, 0)]
        query_hash = query[0].hash_value
        index = FakeIndex([(query_hash, 3, 100)], {3: "weak.wav"})

        with patch.object(MATCH, "min_confident_score", 1e9):
            result = match_query(query, index, sample_rate=11025, hop_length=256)

        self.assertIsNone(result.best)
        self.assertEqual([candidate.path for candidate in result.top_candidates], ["weak.wav"])
        self.assertFalse(result.top_candidates[0].confident)

    def test_candidate_ranked_beyond_fourth_place_is_still_scored(self):
        query = [fp(index + 2, 1, 5, index * 10) for index in range(140)]
        hits = []
        # Four decoys outrank the true song in the old shortlist ranking: the
        # same two hashes in the winning bin, plus two more spread hashes.
        for song_id in range(1, 5):
            chosen = query[song_id * 4 - 4:song_id * 4]
            hits.append((chosen[0].hash_value, song_id, chosen[0].anchor_time + 100))
            hits.append((chosen[1].hash_value, song_id, chosen[1].anchor_time + 101))
            hits.append((chosen[2].hash_value, song_id, chosen[2].anchor_time + 250))
            hits.append((chosen[3].hash_value, song_id, chosen[3].anchor_time + 401))
        # The true song is fifth and has a perfectly concentrated offset, so it
        # wins once it is scored at all.
        hits.append((query[20].hash_value, 5, query[20].anchor_time + 100))
        hits.append((query[21].hash_value, 5, query[21].anchor_time + 101))
        paths = {1: "decoy-1.wav", 2: "decoy-2.wav", 3: "decoy-3.wav", 4: "decoy-4.wav", 5: "true.wav"}
        index = FakeIndex(hits, paths)

        with patch.object(MATCH, "min_confident_score", 0.0), patch.object(
            MATCH, "min_confident_matched_hashes", 1
        ), patch.object(MATCH, "min_confident_coverage_ratio", 0.0), patch.object(
            MATCH, "min_confident_offset_ratio", 0.4
        ), patch.object(MATCH, "score_offset_weight", 0.0), patch.object(
            MATCH, "score_hash_weight", 0.0
        ), patch.object(MATCH, "score_coverage_weight", 0.0), patch.object(
            MATCH, "score_concentration_weight", 1.0
        ):
            result = match_query(query, index, sample_rate=11025, hop_length=256)

        self.assertEqual(len(query), 140)
        self.assertEqual(len(index.queried_hashes), 1)
        self.assertEqual(len(index.queried_hashes[0]), 140)
        self.assertEqual(result.debug.candidate_count, 5)
        self.assertIsNotNone(result.best)
        self.assertEqual(result.best.path, "true.wav")
        self.assertEqual(result.best.best_offset_votes, 2)
        self.assertEqual(result.best.offset_concentration, 1.0)
        self.assertEqual(result.best.matched_hashes, 2)

    def test_offset_split_across_a_bin_boundary_still_counts_together(self):
        query = [fp(10, 10, 5, 0), fp(12, 10, 5, 10)]
        index = FakeIndex(
            [
                (query[0].hash_value, 1, 1),
                (query[1].hash_value, 1, 13),
            ],
            {1: "split.wav"},
        )

        result = match_query(query, index, sample_rate=11025, hop_length=256)

        candidate = result.top_candidates[0]
        self.assertEqual(candidate.best_offset_votes, 2)
        self.assertEqual(candidate.offset_concentration, 1.0)
        self.assertEqual(candidate.best_offset_frames, 0)

    def test_fuzzy_neighbor_hits_cannot_double_vote_for_one_canonical_hash(self):
        fingerprint = fp(10, 10, 5, 0)
        probe = hash_triplet(11, 10, 5)
        self.assertIn(probe, neighbor_hashes(10, 10, 5, 1))
        self.assertNotEqual(probe, fingerprint.hash_value)
        index = FakeIndex(
            [
                (fingerprint.hash_value, 1, 1),
                (probe, 1, 3),
            ],
            {1: "fuzzy.wav"},
        )

        result = match_query(
            [fingerprint], index, sample_rate=11025, hop_length=256, neighbor_freq_bins=1
        )

        candidate = result.top_candidates[0]
        self.assertEqual(candidate.matched_hashes, 1)
        self.assertEqual(candidate.best_offset_votes, 1)
        self.assertEqual(candidate.offset_concentration, 1.0)

    def test_distant_offset_groups_are_not_merged(self):
        query = [fp(index + 10, 10, 5, index * 10) for index in range(4)]
        index = FakeIndex(
            [
                (query[0].hash_value, 1, query[0].anchor_time + 100),
                (query[1].hash_value, 1, query[1].anchor_time + 101),
                (query[2].hash_value, 1, query[2].anchor_time + 200),
                (query[3].hash_value, 1, query[3].anchor_time + 201),
            ],
            {1: "spread.wav"},
        )

        result = match_query(query, index, sample_rate=11025, hop_length=256)

        candidate = result.top_candidates[0]
        self.assertEqual(candidate.matched_hashes, 4)
        self.assertEqual(candidate.best_offset_votes, 2)
        self.assertEqual(candidate.offset_concentration, 0.5)
        self.assertEqual(candidate.best_offset_frames, 100)

    def test_offsets_just_outside_the_neighborhood_are_not_merged(self):
        query = [fp(10, 10, 5, 0), fp(12, 10, 5, 10)]
        index = FakeIndex(
            [
                (query[0].hash_value, 1, 1),
                (query[1].hash_value, 1, 14),
            ],
            {1: "noise.wav"},
        )

        result = match_query(query, index, sample_rate=11025, hop_length=256)

        candidate = result.top_candidates[0]
        self.assertEqual(candidate.matched_hashes, 2)
        self.assertEqual(candidate.best_offset_votes, 1)
        self.assertEqual(candidate.offset_concentration, 0.5)
        self.assertEqual(candidate.best_offset_frames, 0)

    def test_long_noisy_query_with_strong_aligned_votes_stays_confident(self):
        # 1000 unique query hashes, only 45 match (~4.5% < 8% default coverage),
        # but all 45 align cleanly on offset 100.
        query = [fp(index // 20 + 1, index % 20 + 1, 5, index * 4) for index in range(1000)]
        hits = [
            (item.hash_value, 1, item.anchor_time + 100)
            for item in query[:45]
        ]
        index = FakeIndex(hits, {1: "long_match.wav"})
        result = match_query(query, index, sample_rate=11025, hop_length=256)

        self.assertIsNotNone(result.best)
        self.assertTrue(result.best.confident)
        self.assertEqual(result.best.path, "long_match.wav")
        self.assertEqual(result.best.best_offset_votes, 45)
        self.assertLess(result.best.coverage_ratio, MATCH.min_confident_coverage_ratio)

    def test_near_tie_between_top_two_downgrades_high_to_medium(self):
        query = [fp(index + 1, 10, 5, index * 10) for index in range(50)]
        hits = []
        for item in query[:40]:
            hits.append((item.hash_value, 1, item.anchor_time + 100))
        for item in query[:38]:
            hits.append((item.hash_value, 2, item.anchor_time + 200))
        index = FakeIndex(hits, {1: "song_a.wav", 2: "song_b.wav"})

        result = match_query(query, index, sample_rate=11025, hop_length=256)

        self.assertIsNotNone(result.best)
        self.assertEqual(result.best.path, "song_a.wav")
        self.assertTrue(result.best.confident)
        self.assertEqual(result.best.confidence, "medium")

    def test_streaming_iter_query_hashes_matches_batch_results_and_respects_stop(self):
        import tempfile
        from pathlib import Path
        from threading import Event
        from music_id.index_db import FingerprintIndex

        query = [fp(index + 1, 2, 5, index * 10) for index in range(10)]
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            index = FingerprintIndex(db_path, mode="build")
            try:
                index.add_song_result_batch([
                    {
                        "path": "song.wav",
                        "file_size": 100,
                        "mtime": 1.0,
                        "duration": 20.0,
                        "fingerprints": [(item.hash_value, item.anchor_time + 50) for item in query],
                    }
                ])
                all_rows = index.query_hashes([item.hash_value for item in query], chunk_size=3)
                streamed_rows = [
                    row
                    for batch in index.iter_query_hashes([item.hash_value for item in query], chunk_size=3)
                    for row in batch
                ]
                self.assertEqual(all_rows, streamed_rows)

                stop_event = Event()
                stop_event.set()
                cancelled = match_query(
                    query,
                    index,
                    sample_rate=11025,
                    hop_length=256,
                    stop_event=stop_event,
                )
                self.assertIsNone(cancelled.best)
                self.assertEqual(cancelled.top_candidates, [])
            finally:
                index.close()


    def test_scattered_unaligned_hashes_cannot_outscore_concentrated_match(self):
        query = [fp(index // 20 + 1, index % 20 + 1, 5, index * 4) for index in range(200)]
        hits = []
        # True song: 30 hashes aligned at offset +100, plus 10 scattered hashes.
        for item in query[:30]:
            hits.append((item.hash_value, 1, item.anchor_time + 100))
        for i, item in enumerate(query[30:40]):
            hits.append((item.hash_value, 1, item.anchor_time + 300 + i * 50))
        # Long decoy: 160 hashes spread evenly across 16 distant offset bins (10 each).
        for i, item in enumerate(query[:160]):
            offset = 100 + (i // 10) * 100
            hits.append((item.hash_value, 2, item.anchor_time + offset))

        index = FakeIndex(hits, {1: "true_song.wav", 2: "long_decoy.wav"})
        result = match_query(query, index, sample_rate=11025, hop_length=256)

        self.assertIsNotNone(result.best)
        self.assertEqual(result.best.path, "true_song.wav")
        self.assertEqual(result.best.confidence, "high")
        self.assertTrue(result.best.confident)

        decoy = next(c for c in result.top_candidates if c.path == "long_decoy.wav")
        self.assertEqual(decoy.confidence, "low")
        self.assertFalse(decoy.confident)
        self.assertGreater(result.best.score, decoy.score * 4)

    def test_adding_unaligned_noise_hits_lowers_candidate_score(self):
        query = [fp(index // 20 + 1, index % 20 + 1, 5, index * 4) for index in range(120)]
        aligned_hits = [(item.hash_value, 1, item.anchor_time + 100) for item in query[:25]]
        noise_hits = [
            (item.hash_value, 1, item.anchor_time + 300 + i * 50)
            for i, item in enumerate(query[25:100])
        ]

        clean_result = match_query(
            query,
            FakeIndex(aligned_hits, {1: "song.wav"}),
            sample_rate=11025,
            hop_length=256,
        )
        noisy_result = match_query(
            query,
            FakeIndex(aligned_hits + noise_hits, {1: "song.wav"}),
            sample_rate=11025,
            hop_length=256,
        )

        clean_cand = clean_result.top_candidates[0]
        noisy_cand = noisy_result.top_candidates[0]
        self.assertLess(noisy_cand.score, clean_cand.score)


if __name__ == "__main__":
    unittest.main()
