from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from music_id.config import DEBUG, MATCH
from music_id.fingerprint import Fingerprint, neighbor_hashes
from music_id.index_db import FingerprintIndex
from music_id.utils import format_seconds, seconds_from_frames


@dataclass
class MatchCandidate:
    song_id: int
    path: str
    score: float
    matched_hashes: int
    unique_matched_hashes: int
    coverage_ratio: float
    offset_concentration: float
    best_offset_frames: int
    best_offset_seconds: float
    best_offset_votes: int
    confidence: str
    confident: bool


@dataclass
class MatchDebugInfo:
    query_peak_count: int
    query_fingerprint_count: int
    query_unique_hash_count: int
    candidate_count: int
    candidate_summaries: List[Dict[str, float | int | str]]


@dataclass
class MatchResult:
    best: MatchCandidate | None
    top_candidates: List[MatchCandidate]
    query_fingerprint_count: int
    debug: MatchDebugInfo


def _confidence_label(
    score: float,
    matched_hashes: int,
    coverage_ratio: float,
    offset_concentration: float,
    best_offset_votes: int = 0,
) -> tuple[str, bool]:
    base_ok = (
        score >= MATCH.min_confident_score
        and matched_hashes >= MATCH.min_confident_matched_hashes
        and offset_concentration >= MATCH.min_confident_offset_ratio
    )
    strong_aligned_evidence = best_offset_votes >= max(MATCH.min_confident_matched_hashes * 2, 40)
    confident = base_ok and (
        coverage_ratio >= MATCH.min_confident_coverage_ratio or strong_aligned_evidence
    )

    if confident and score >= MATCH.min_confident_score * 1.8:
        return "high", True
    if confident:
        return "medium", True
    if score > 0:
        return "low", False
    return "none", False


def _compute_candidate_score(
    best_offset_votes: int,
    matched_hashes: int,
    coverage_ratio: float,
    offset_concentration: float,
) -> float:
    concentration = max(0.0, min(1.0, float(offset_concentration)))
    aligned_votes = float(best_offset_votes)
    # Weight hash support and coverage by time-offset concentration so long or
    # dense unrelated tracks cannot inflate their score via scattered random
    # hash collisions (reduces to the original terms when concentration == 1.0).
    aligned_hash_support = float(matched_hashes) * concentration * concentration
    aligned_coverage = float(coverage_ratio) * concentration

    # Smoothly discount vote volume when concentration is below the confidence
    # gate so low-confidence background hits stay well below aligned matches.
    min_conc = float(MATCH.min_confident_offset_ratio)
    alignment_factor = (
        concentration / min_conc
        if min_conc > 0.0 and concentration < min_conc
        else 1.0
    )

    vote_score = (
        MATCH.score_offset_weight * aligned_votes
        + MATCH.score_hash_weight * aligned_hash_support
    ) * alignment_factor
    ratio_score = (
        MATCH.score_coverage_weight * float(aligned_coverage * 100.0)
        + MATCH.score_concentration_weight * float(concentration * 100.0)
    )
    return vote_score + ratio_score


def _resolve_probe_aliases(
    query_fingerprints: Sequence[Fingerprint],
    query_hashes: set[int],
    neighbor_freq_bins: int,
) -> Dict[int, int]:
    if neighbor_freq_bins <= 0:
        return {}

    representatives: Dict[int, Fingerprint] = {}
    for fingerprint in query_fingerprints:
        representatives.setdefault(fingerprint.hash_value, fingerprint)

    probe_candidates: Dict[int, set[int]] = defaultdict(set)
    for canonical_hash, fingerprint in representatives.items():
        for probe in neighbor_hashes(
            fingerprint.freq1_bin,
            fingerprint.freq2_bin,
            fingerprint.delta_t_bin,
            neighbor_freq_bins,
        ):
            if probe not in query_hashes:
                probe_candidates[probe].add(canonical_hash)

    probe_to_canonical: Dict[int, int] = {}
    for probe, candidates in probe_candidates.items():
        if len(candidates) == 1:
            probe_to_canonical[probe] = next(iter(candidates))

    return probe_to_canonical


# Every canonical query hash is looked up; the index batches those lookups
# internally. Exact scoring runs over every song with a hit.
Hit = Tuple[int, int, int]

# Offset votes are collected in fixed-size bins. Scoring then lets each populated
# bin represent a finite neighborhood, so a true offset that falls either side of
# a bin boundary is still counted together. Neighboring bins contribute their
# hash sets once, so a hash votes at most once even when fuzzy probes or repeated
# anchors land in several bins, and distant vote groups never merge.
_OFFSET_NEIGHBORHOOD_BINS = 1


def _best_offset_bin(offset_hashes: Dict[int, set[int]]) -> Tuple[int, int]:
    best_bin = 0
    best_votes = -1
    best_local = -1
    for offset_bin in sorted(offset_hashes):
        nearby_hashes: set[int] = set()
        for neighbor in range(offset_bin - _OFFSET_NEIGHBORHOOD_BINS, offset_bin + _OFFSET_NEIGHBORHOOD_BINS + 1):
            nearby_hashes.update(offset_hashes.get(neighbor, ()))
        candidate = (len(nearby_hashes), len(offset_hashes[offset_bin]))
        if candidate > (best_votes, best_local):
            best_bin = offset_bin
            best_votes = candidate[0]
            best_local = candidate[1]
    return best_bin, best_votes


def _empty_match_result(
    query_fingerprint_count: int,
    query_peak_count: int,
    query_unique_hash_count: int,
) -> MatchResult:
    return MatchResult(
        best=None,
        top_candidates=[],
        query_fingerprint_count=query_fingerprint_count,
        debug=MatchDebugInfo(
            query_peak_count=query_peak_count,
            query_fingerprint_count=query_fingerprint_count,
            query_unique_hash_count=query_unique_hash_count,
            candidate_count=0,
            candidate_summaries=[],
        ),
    )


def _score_hit_batches(
    query_fingerprints: Sequence[Fingerprint],
    query_map: Dict[int, set[int]],
    probe_to_canonical: Dict[int, int],
    hit_batches: Iterable[Sequence[Hit]],
    index: FingerprintIndex,
    sample_rate: int,
    hop_length: int,
    query_peak_count: int,
    stop_event=None,
) -> MatchResult:
    song_offset_hashes: Dict[int, Dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    song_unique_hashes: Dict[int, set[int]] = defaultdict(set)
    for batch in hit_batches:
        if stop_event is not None and stop_event.is_set():
            return _empty_match_result(len(query_fingerprints), query_peak_count, len(query_map))
        seen_hits: set[Hit] = set()
        for hit_index, (hash_value, song_id, db_anchor_time) in enumerate(batch):
            if stop_event is not None and hit_index % 2048 == 0 and stop_event.is_set():
                return _empty_match_result(len(query_fingerprints), query_peak_count, len(query_map))
            hit = (hash_value, song_id, db_anchor_time)
            if hit in seen_hits:
                continue
            seen_hits.add(hit)
            if hash_value in query_map:
                canonical_hash = hash_value
            else:
                canonical_hash = probe_to_canonical.get(hash_value)
                if canonical_hash is None:
                    continue
            song_unique_hashes[song_id].add(canonical_hash)
            for query_anchor_time in query_map[canonical_hash]:
                offset_bin = (db_anchor_time - query_anchor_time) // MATCH.offset_bin_size_frames
                song_offset_hashes[song_id][offset_bin].add(canonical_hash)

    if stop_event is not None and stop_event.is_set():
        return _empty_match_result(len(query_fingerprints), query_peak_count, len(query_map))
    if not song_offset_hashes:
        return _empty_match_result(len(query_fingerprints), query_peak_count, len(query_map))

    song_info_map = index.get_song_info_map()
    candidates: List[MatchCandidate] = []
    for song_id, offset_hashes in song_offset_hashes.items():
        if not offset_hashes:
            continue
        best_offset_bin, best_votes = _best_offset_bin(offset_hashes)
        matched_hashes = len(song_unique_hashes[song_id])
        coverage_ratio = matched_hashes / float(len(query_map))
        offset_concentration = best_votes / float(matched_hashes)
        score = _compute_candidate_score(
            best_offset_votes=best_votes,
            matched_hashes=matched_hashes,
            coverage_ratio=coverage_ratio,
            offset_concentration=offset_concentration,
        )
        confidence, confident = _confidence_label(
            score=score,
            matched_hashes=matched_hashes,
            coverage_ratio=coverage_ratio,
            offset_concentration=offset_concentration,
            best_offset_votes=best_votes,
        )
        best_offset_frames = best_offset_bin * MATCH.offset_bin_size_frames
        path = song_info_map.get(song_id, {}).get("path", f"<song:{song_id}>")
        candidates.append(
            MatchCandidate(
                song_id=song_id,
                path=path,
                score=score,
                matched_hashes=matched_hashes,
                unique_matched_hashes=matched_hashes,
                coverage_ratio=coverage_ratio,
                offset_concentration=offset_concentration,
                best_offset_frames=best_offset_frames,
                best_offset_seconds=seconds_from_frames(
                    best_offset_frames,
                    sample_rate,
                    hop_length,
                ),
                best_offset_votes=best_votes,
                confidence=confidence,
                confident=confident,
            )
        )

    candidates.sort(
        key=lambda candidate: (
            not candidate.confident,
            -candidate.score,
            -candidate.best_offset_votes,
            -candidate.unique_matched_hashes,
            candidate.path,
        )
    )
    if (
        len(candidates) >= 2
        and candidates[0].confident
        and candidates[1].confident
        and candidates[0].confidence == "high"
        and candidates[0].best_offset_votes >= 10
        and candidates[1].best_offset_votes >= candidates[0].best_offset_votes * 0.85
    ):
        candidates[0].confidence = "medium"

    top_candidates = candidates[: max(0, MATCH.top_k)]
    best = top_candidates[0] if top_candidates and top_candidates[0].confident else None
    debug_candidate_count = min(DEBUG.top_candidate_details, len(candidates))
    return MatchResult(
        best=best,
        top_candidates=top_candidates,
        query_fingerprint_count=len(query_fingerprints),
        debug=MatchDebugInfo(
            query_peak_count=query_peak_count,
            query_fingerprint_count=len(query_fingerprints),
            query_unique_hash_count=len(query_map),
            candidate_count=len(candidates),
            candidate_summaries=[
                {
                    "path": candidate.path,
                    "score": round(candidate.score, 2),
                    "matched_hashes": candidate.matched_hashes,
                    "unique_matched_hashes": candidate.unique_matched_hashes,
                    "best_offset_votes": candidate.best_offset_votes,
                    "coverage_ratio": round(candidate.coverage_ratio, 4),
                    "offset_concentration": round(candidate.offset_concentration, 4),
                }
                for candidate in candidates[:debug_candidate_count]
            ],
        ),
    )


def _iter_index_hit_batches(
    index: FingerprintIndex,
    hashes: Sequence[int],
    progress_callback,
    label: str,
    stop_event=None,
) -> Iterable[Sequence[Hit]]:
    on_batch = None
    if progress_callback is not None:
        def on_batch(done: int, total: int) -> None:
            progress_callback(f"{label} [{done}/{total}]")

    if hasattr(index, "iter_query_hashes"):
        yield from index.iter_query_hashes(
            hashes,
            progress=on_batch,
            stop_event=stop_event,
        )
        return

    if stop_event is not None and stop_event.is_set():
        return
    if progress_callback is None:
        yield index.query_hashes(hashes)
        return
    try:
        yield index.query_hashes(hashes, progress=on_batch)
    except TypeError:
        progress_callback(f"{label} [1/1]")
        yield index.query_hashes(hashes)


def match_query(
    query_fingerprints: Sequence[Fingerprint],
    index: FingerprintIndex,
    sample_rate: int,
    hop_length: int,
    query_peak_count: int = 0,
    neighbor_freq_bins: int = 0,
    progress_callback: Optional[Callable[[str], None]] = None,
    stop_event=None,
) -> MatchResult:
    if not query_fingerprints:
        return _empty_match_result(0, query_peak_count, 0)

    query_map: Dict[int, set[int]] = defaultdict(set)
    for fingerprint in query_fingerprints:
        query_map[fingerprint.hash_value].add(fingerprint.anchor_time)

    probe_to_canonical = _resolve_probe_aliases(
        query_fingerprints,
        set(query_map),
        neighbor_freq_bins,
    )
    # Each canonical query hash contributes at most one vote to an offset
    # neighborhood, whether it hits directly or through a fuzzy probe.
    lookup_hashes = list(query_map)
    lookup_hashes.extend(probe_to_canonical)
    hit_batches = _iter_index_hit_batches(
        index,
        lookup_hashes,
        progress_callback,
        "检索曲库",
        stop_event=stop_event,
    )

    return _score_hit_batches(
        query_fingerprints,
        query_map,
        probe_to_canonical,
        hit_batches,
        index,
        sample_rate,
        hop_length,
        query_peak_count,
        stop_event=stop_event,
    )


def format_match_output(result: MatchResult) -> str:
    if not result.best:
        lines = ["No confident match found."]
        if result.top_candidates:
            lines.append("Unconfirmed candidates:")
            for idx, candidate in enumerate(result.top_candidates, start=1):
                lines.append(
                    f"  {idx}. {candidate.path} score={candidate.score:.2f} "
                    f"confidence={candidate.confidence}"
                )
        if DEBUG.enabled:
            lines.extend(
                [
                    "",
                    "Debug:",
                    f"  query_peaks: {result.debug.query_peak_count}",
                    f"  query_fingerprints: {result.debug.query_fingerprint_count}",
                    f"  query_unique_hashes: {result.debug.query_unique_hash_count}",
                    f"  candidate_count: {result.debug.candidate_count}",
                ]
            )
        return "\n".join(lines) + "\n"

    best = result.best
    lines = [
        "Best match:",
        f"  file: {best.path}",
        f"  score: {best.score:.2f}",
        f"  matched_hashes: {best.matched_hashes}",
        f"  unique_matched_hashes: {best.unique_matched_hashes}",
        f"  best_offset_votes: {best.best_offset_votes}",
        f"  best_offset: {format_seconds(best.best_offset_seconds)}",
        f"  coverage_ratio: {best.coverage_ratio:.3f}",
        f"  offset_concentration: {best.offset_concentration:.3f}",
        f"  confidence: {best.confidence}",
        f"  query_fingerprints: {result.query_fingerprint_count}",
        "  confident: yes",
        "",
        "Top candidates:",
    ]

    for idx, candidate in enumerate(result.top_candidates, start=1):
        lines.append(
            f"  {idx}. {candidate.path}    "
            f"score={candidate.score:.2f} matched_hashes={candidate.matched_hashes} "
            f"best_offset_votes={candidate.best_offset_votes} "
            f"coverage={candidate.coverage_ratio:.3f} "
            f"concentration={candidate.offset_concentration:.3f} "
            f"offset={format_seconds(candidate.best_offset_seconds)} "
            f"confidence={candidate.confidence}"
        )

    if DEBUG.enabled:
        lines.extend(
            [
                "",
                "Debug:",
                f"  query_peaks: {result.debug.query_peak_count}",
                f"  query_fingerprints: {result.debug.query_fingerprint_count}",
                f"  query_unique_hashes: {result.debug.query_unique_hash_count}",
                f"  candidate_count: {result.debug.candidate_count}",
            ]
        )
        for idx, item in enumerate(result.debug.candidate_summaries, start=1):
            lines.append(
                f"  candidate_{idx}: path={item['path']} "
                f"score={item['score']} matched_hashes={item['matched_hashes']} "
                f"unique_matched_hashes={item['unique_matched_hashes']} "
                f"best_offset_votes={item['best_offset_votes']} "
                f"coverage={item['coverage_ratio']} concentration={item['offset_concentration']}"
            )

    return "\n".join(lines) + "\n"
