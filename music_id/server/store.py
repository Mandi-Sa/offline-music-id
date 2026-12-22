"""Pure-Python UI state persistence, track metadata parsing, and cover art extraction (zero Qt dependency)."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, List

from music_id import config as _config

VALID_THEMES = ("system", "light", "dark")
VALID_ACCENTS = ("rose", "blue", "indigo", "green")
_MAX_RECENT_LIBS = 6
_MAX_RECENT_MATCHES = 20

QUERY_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".flac",
    ".m4a",
    ".ogg",
    ".opus",
    ".aac",
    ".wma",
    ".mp4",
    ".mkv",
    ".webm",
    ".mov",
    ".m4v",
}


@dataclass
class RecentMatchEntry:
    path: str
    title: str
    artist_or_folder: str
    score: float
    confidence: str
    offset_seconds: float
    mode: str
    timestamp: float


@dataclass
class DesktopStateData:
    theme: str = "system"
    accent: str = "rose"
    sidebar_collapsed: bool = False
    auto_query_on_drop: bool = True
    last_library_dir: str = ""
    recent_libraries: List[str] = field(default_factory=list)
    recent_matches: List[RecentMatchEntry] = field(default_factory=list)


@dataclass(frozen=True)
class TrackDisplayInfo:
    path: str
    title: str
    artist_or_folder: str
    ext_badge: str
    size_str: str


def format_file_size(num_bytes: int | None) -> str:
    if num_bytes is None or num_bytes < 0:
        return "未知大小"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def parse_track_metadata(path_str: str, *, include_disk_size: bool = True) -> TrackDisplayInfo:
    path = Path(path_str)
    stem = path.stem or str(path_str)
    ext_badge = path.suffix.lstrip(".").upper() or "AUDIO"

    title = stem
    artist = ""
    match = re.match(r"^\s*(.+?)\s*[-–—]\s*(.+?)\s*$", stem)
    if match:
        artist, title = match.group(1).strip(), match.group(2).strip()
    parent_name = path.parent.name if path.parent and path.parent.name else ""
    artist_or_folder = artist or parent_name or "本地曲库"
    if artist and parent_name and parent_name.lower() not in artist.lower():
        artist_or_folder = f"{artist} · {parent_name}"

    size_str = "未知大小"
    if include_disk_size:
        try:
            if path.is_file():
                size_str = format_file_size(path.stat().st_size)
        except OSError:
            size_str = "未知大小"

    return TrackDisplayInfo(
        path=str(path_str),
        title=title or stem,
        artist_or_folder=artist_or_folder,
        ext_badge=ext_badge,
        size_str=size_str,
    )


def choose_dropped_query_file(paths: Iterable[str]) -> Path | None:
    for raw in paths:
        if not raw:
            continue
        p = Path(raw)
        try:
            if p.is_file() and p.suffix.lower() in QUERY_EXTENSIONS:
                return p
        except OSError:
            continue
    return None


def choose_dropped_directory(paths: Iterable[str]) -> Path | None:
    for raw in paths:
        if not raw:
            continue
        p = Path(raw)
        try:
            if p.is_dir():
                return p
        except OSError:
            continue
    return None


def extract_embedded_cover(path_str: str) -> tuple[bytes, str] | None:
    """Extract embedded cover art bytes & mime type via mutagen if installed."""
    path = Path(path_str)
    if not path.is_file():
        return None
    try:
        import mutagen  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        audio = mutagen.File(str(path))
        if audio is None:
            return None
        if hasattr(audio, "pictures") and audio.pictures:
            pic = audio.pictures[0]
            return bytes(pic.data), getattr(pic, "mime", None) or "image/jpeg"
        if hasattr(audio, "tags") and audio.tags is not None:
            tags = audio.tags
            for key in list(tags.keys()):
                if str(key).startswith("APIC"):
                    pic = tags[key]
                    if hasattr(pic, "data"):
                        return bytes(pic.data), getattr(pic, "mime", None) or "image/jpeg"
            if "covr" in tags and tags["covr"]:
                raw = bytes(tags["covr"][0])
                mime = "image/png" if raw.startswith(b"\x89PNG") else "image/jpeg"
                return raw, mime
    except Exception:
        return None
    return None


class DesktopStateStore:
    """Stores UI preferences alongside CONFIG_FILE using the exact ui_state.json schema."""

    def __init__(self, path: Path | None = None) -> None:
        self._explicit_path = path
        self.data = DesktopStateData()
        self.load()

    @property
    def path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(_config.CONFIG_FILE).parent / "ui_state.json"

    def load(self) -> DesktopStateData:
        target = self.path
        if not target.exists():
            self.data = DesktopStateData()
            return self.data
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return self.data
            theme = raw.get("theme", "system")
            if theme not in VALID_THEMES:
                theme = "system"
            accent = raw.get("accent", "rose")
            if accent not in VALID_ACCENTS:
                accent = "rose"
            recent_libs = [
                str(p) for p in raw.get("recent_libraries", []) if isinstance(p, str) and p.strip()
            ][:_MAX_RECENT_LIBS]
            matches: List[RecentMatchEntry] = []
            for item in raw.get("recent_matches", []):
                if not isinstance(item, dict) or not item.get("path"):
                    continue
                matches.append(
                    RecentMatchEntry(
                        path=str(item["path"]),
                        title=str(item.get("title") or Path(str(item["path"])).stem),
                        artist_or_folder=str(item.get("artist_or_folder") or ""),
                        score=float(item.get("score") or 0.0),
                        confidence=str(item.get("confidence") or "none"),
                        offset_seconds=float(item.get("offset_seconds") or 0.0),
                        mode=str(item.get("mode") or "file"),
                        timestamp=float(item.get("timestamp") or 0.0),
                    )
                )
            self.data = DesktopStateData(
                theme=theme,
                accent=accent,
                sidebar_collapsed=bool(raw.get("sidebar_collapsed", False)),
                auto_query_on_drop=bool(raw.get("auto_query_on_drop", True)),
                last_library_dir=str(raw.get("last_library_dir") or ""),
                recent_libraries=recent_libs,
                recent_matches=matches[:_MAX_RECENT_MATCHES],
            )
        except Exception:
            self.data = DesktopStateData()
        return self.data

    def save(self) -> None:
        target = self.path
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "theme": self.data.theme,
                "accent": self.data.accent,
                "sidebar_collapsed": self.data.sidebar_collapsed,
                "auto_query_on_drop": self.data.auto_query_on_drop,
                "last_library_dir": self.data.last_library_dir,
                "recent_libraries": self.data.recent_libraries[:_MAX_RECENT_LIBS],
                "recent_matches": [asdict(m) for m in self.data.recent_matches[:_MAX_RECENT_MATCHES]],
            }
            fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False, indent=2)
                    fh.flush()
                os.replace(tmp, target)
            except Exception:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            pass

    def remember_library(self, library_dir: Path | str) -> None:
        text = str(library_dir).strip()
        if not text:
            return
        self.data.last_library_dir = text
        deduped = [text] + [p for p in self.data.recent_libraries if os.path.normcase(p) != os.path.normcase(text)]
        self.data.recent_libraries = deduped[:_MAX_RECENT_LIBS]
        self.save()

    def record_match(
        self,
        *,
        path: str,
        score: float,
        confidence: str,
        offset_seconds: float,
        mode: str,
    ) -> RecentMatchEntry:
        info = parse_track_metadata(path)
        entry = RecentMatchEntry(
            path=str(path),
            title=info.title,
            artist_or_folder=info.artist_or_folder,
            score=float(score),
            confidence=str(confidence),
            offset_seconds=max(0.0, float(offset_seconds)),
            mode=str(mode),
            timestamp=time.time(),
        )
        filtered = [
            item
            for item in self.data.recent_matches
            if not (os.path.normcase(item.path) == os.path.normcase(entry.path) and abs(item.timestamp - entry.timestamp) < 60)
        ]
        self.data.recent_matches = [entry, *filtered][:_MAX_RECENT_MATCHES]
        self.save()
        return entry
