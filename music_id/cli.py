from __future__ import annotations

import argparse
import math
import sys
import threading
from pathlib import Path
from typing import Optional

from music_id.audio import save_wav
from music_id.capture import CaptureError, list_capture_devices
from music_id.live_query import LiveProgress, format_live_match_output, live_query_library
from music_id.matcher import format_match_output
from music_id.service import (
    LibraryBuildError,
    QueryError,
    build_library,
    query_library,
    summarize_build_metadata,
)


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer >= 1") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be an integer >= 1")
    return parsed


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a finite number > 0") from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise argparse.ArgumentTypeError("must be a finite number > 0")
    return parsed


def _format_device_list(devices) -> str:
    loopbacks = [d for d in devices if d.source == "loopback"]
    mics = [d for d in devices if d.source == "mic"]
    lines = ["Loopback devices:"]
    if loopbacks:
        for d in loopbacks:
            suffix = " [default]" if d.is_default else ""
            lines.append(f"  [{d.index}] {d.name} ({d.sample_rate} Hz, {d.channels}ch){suffix}")
    else:
        lines.append("  (none)")
    lines.append("Microphone devices:")
    if mics:
        for d in mics:
            suffix = " [default]" if d.is_default else ""
            lines.append(f"  [{d.index}] {d.name} ({d.sample_rate} Hz, {d.channels}ch){suffix}")
    else:
        lines.append("  (none)")
    return "\n".join(lines) + "\n"


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="music-id",
        description="Offline music identification tool based on spectral peak fingerprints.",
        epilog="Default query mode: music-id -d <dir> <query_file> [--rebuild] [--no-auto-build] [--thread N]",
    )

    subparsers = parser.add_subparsers(dest="command")

    build_parser = subparsers.add_parser(
        "build",
        help="Build or rebuild fingerprint index for a music library.",
    )
    build_parser.add_argument(
        "-d",
        "--directory",
        required=True,
        help="Path to the music library directory.",
    )
    build_parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Clear existing index and rebuild from scratch.",
    )
    build_parser.add_argument(
        "--thread",
        type=_positive_int,
        default=None,
        help="Build worker threads, e.g. --thread 2",
    )

    query_parser = subparsers.add_parser(
        "query",
        help="Query a recording against the local fingerprint index.",
    )
    query_parser.add_argument(
        "-d",
        "--directory",
        required=True,
        help="Path to the music library directory.",
    )
    query_parser.add_argument(
        "query_file",
        help="Path to the query audio file.",
    )
    query_parser.add_argument(
        "--no-auto-build",
        action="store_true",
        help="Do not auto-build index if it does not exist.",
    )
    query_parser.add_argument(
        "--thread",
        type=_positive_int,
        default=None,
        help="Build worker threads for auto-build, e.g. --thread 2",
    )

    listen_parser = subparsers.add_parser(
        "listen",
        help="Capture live system playback or microphone audio and identify it.",
    )
    listen_parser.add_argument(
        "-d",
        "--directory",
        default=None,
        help="Path to the music library directory (required unless --list-devices is used).",
    )
    listen_parser.add_argument(
        "--source",
        choices=("loopback", "mic"),
        default="loopback",
        help="Audio capture source: loopback (system playback) or mic.",
    )
    listen_parser.add_argument(
        "--device",
        default=None,
        help="Device index or name substring.",
    )
    listen_parser.add_argument(
        "--list-devices",
        action="store_true",
        help="List available capture devices and exit.",
    )
    listen_parser.add_argument(
        "--timeout",
        type=_positive_float,
        default=None,
        help="Max listen duration in seconds.",
    )
    listen_parser.add_argument(
        "--save-wav",
        default=None,
        help="Optional WAV output path to save the captured audio.",
    )
    listen_parser.add_argument(
        "--no-auto-build",
        action="store_true",
        help="Do not auto-build index if it does not exist.",
    )
    listen_parser.add_argument(
        "--thread",
        type=_positive_int,
        default=None,
        help="Build worker threads for auto-build, e.g. --thread 2",
    )

    return parser


def create_default_query_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="music-id",
        description="Offline music identification tool based on spectral peak fingerprints.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        required=True,
        help="Path to the music library directory.",
    )
    parser.add_argument(
        "query_file",
        help="Path to the query audio file.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Rebuild index before query.",
    )
    parser.add_argument(
        "--no-auto-build",
        action="store_true",
        help="Do not auto-build index if it does not exist.",
    )
    parser.add_argument(
        "--thread",
        type=_positive_int,
        default=None,
        help="Build worker threads, e.g. --thread 2",
    )
    return parser


def run_cli(argv: Optional[list[str]] = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        create_parser().print_help()
        return 1

    stop_event = threading.Event()

    try:
        if args_list[0] in ("-h", "--help", "build", "query", "listen"):
            parser = create_parser()
            args = parser.parse_args(args_list)
            if args.command == "build":
                library_dir = Path(args.directory)
                metadata = build_library(
                    library_dir,
                    rebuild=args.rebuild,
                    thread_count=args.thread,
                    stop_event=stop_event,
                )
                print(summarize_build_metadata(metadata, library_dir))
                return 0

            if args.command == "query":
                library_dir = Path(args.directory)
                result = query_library(
                    library_dir=library_dir,
                    query_file=Path(args.query_file),
                    auto_build=not args.no_auto_build,
                    thread_count=args.thread,
                    stop_event=stop_event,
                )
                print(format_match_output(result), end="")
                return 0

            if args.command == "listen":
                if args.list_devices:
                    print(_format_device_list(list_capture_devices()), end="")
                    return 0
                if not args.directory:
                    print(
                        "Error: -d/--directory is required unless --list-devices is specified.",
                        file=sys.stderr,
                    )
                    return 2

                last_status = [None]

                def report_live_progress(progress: LiveProgress) -> None:
                    if progress.stage == "listening":
                        key = (progress.stage, int(progress.elapsed_s))
                    else:
                        key = (progress.stage, progress.message)
                    if key == last_status[0]:
                        return
                    last_status[0] = key
                    print(f"[{progress.stage}] {progress.message}", file=sys.stderr)

                outcome = live_query_library(
                    library_dir=Path(args.directory),
                    source=args.source,
                    device=args.device,
                    auto_build=not args.no_auto_build,
                    thread_count=args.thread,
                    max_listen_s=args.timeout,
                    progress_callback=report_live_progress,
                    stop_event=stop_event,
                )
                if args.save_wav and outcome.raw_audio is not None and outcome.raw_audio.size > 0:
                    saved_path = save_wav(Path(args.save_wav), outcome.raw_audio, outcome.sample_rate)
                    print(f"Saved recording to: {saved_path}", file=sys.stderr)
                print(format_live_match_output(outcome), end="")
                return 130 if outcome.status == "cancelled" else 0

            parser.print_help()
            return 1

        args = create_default_query_parser().parse_args(args_list)
        library_dir = Path(args.directory)

        if args.rebuild:
            metadata = build_library(
                library_dir,
                rebuild=True,
                thread_count=args.thread,
                stop_event=stop_event,
            )
            print(summarize_build_metadata(metadata, library_dir))

        result = query_library(
            library_dir=library_dir,
            query_file=Path(args.query_file),
            auto_build=not args.no_auto_build,
            thread_count=args.thread,
            stop_event=stop_event,
        )
        print(format_match_output(result), end="")
        return 0

    except KeyboardInterrupt:
        stop_event.set()
        print("Interrupted.", file=sys.stderr)
        return 130
    except (CaptureError, LibraryBuildError, QueryError, FileNotFoundError, NotADirectoryError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
