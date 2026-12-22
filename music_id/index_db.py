import json
import sqlite3
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from music_id.config import INDEX
from music_id.fingerprint import Fingerprint
from music_id.utils import chunked, ensure_dir, resolve_path


def _fingerprint_pairs(fingerprints) -> Iterable[Tuple[int, int]]:
    if hasattr(fingerprints, "ndim"):
        for hash_value, anchor_time in fingerprints:
            yield int(hash_value), int(anchor_time)
        return
    for fingerprint in fingerprints:
        if isinstance(fingerprint, tuple):
            yield int(fingerprint[0]), int(fingerprint[1])
        else:
            yield int(fingerprint.hash_value), int(fingerprint.anchor_time)


class FingerprintIndex:
    def __init__(self, db_path: Path, mode: str = "query"):
        self.db_path = Path(db_path)
        self.mode = mode
        self.in_transaction = False

        ensure_dir(self.db_path.parent)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self._configure_connection(mode=mode)
        if mode == "build" or not self._has_core_tables():
            self._create_tables()

    def _has_core_tables(self) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'songs'"
        ).fetchone()
        return row is not None

    def _configure_connection(self, mode: str) -> None:
        """
        Use different SQLite tuning for build vs query workloads.
        """
        self.conn.execute("PRAGMA busy_timeout=30000;")
        self.conn.execute("PRAGMA temp_store=MEMORY;")
        self.conn.execute("PRAGMA foreign_keys=ON;")

        if mode == "build":
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.execute("PRAGMA cache_size=-262144;")
            self.conn.execute("PRAGMA mmap_size=268435456;")
            self.conn.execute("PRAGMA locking_mode=EXCLUSIVE;")
            self.conn.execute("PRAGMA threads=8;")
        else:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.execute("PRAGMA cache_size=-65536;")
            self.conn.execute("PRAGMA mmap_size=134217728;")

    def close(self) -> None:
        if self.in_transaction or self.conn.in_transaction:
            self.rollback()
        self.conn.close()

    def begin(self) -> None:
        if not self.in_transaction:
            self.conn.execute("BEGIN")
            self.in_transaction = True

    def commit(self) -> None:
        if self.in_transaction:
            self.conn.commit()
            self.in_transaction = False
        else:
            self.conn.commit()

    def rollback(self) -> None:
        if self.in_transaction:
            self.conn.rollback()
            self.in_transaction = False
        else:
            self.conn.rollback()

    def _auto_commit(self) -> None:
        if not self.in_transaction:
            self.conn.commit()

    def _create_tables(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS songs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                file_size INTEGER,
                mtime REAL,
                duration REAL,
                fingerprint_count INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS fingerprints (
                hash_value INTEGER NOT NULL,
                song_id INTEGER NOT NULL,
                anchor_time INTEGER NOT NULL,
                FOREIGN KEY(song_id) REFERENCES songs(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_fingerprints_hash
            ON fingerprints(hash_value, song_id, anchor_time);

            CREATE INDEX IF NOT EXISTS idx_fingerprints_song
            ON fingerprints(song_id);

            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def ensure_indexes(self) -> None:
        self.conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_fingerprints_hash
            ON fingerprints(hash_value, song_id, anchor_time)
            """
        )
        self.conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_fingerprints_song
            ON fingerprints(song_id)
            """
        )
        self._auto_commit()

    def clear(self) -> None:
        self.conn.executescript(
            """
            DELETE FROM fingerprints;
            DELETE FROM songs;
            DELETE FROM metadata;
            """
        )
        self._auto_commit()

    def set_metadata(self, key: str, value: Dict) -> None:
        self.conn.execute(
            """
            INSERT INTO metadata(key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self._auto_commit()

    def get_metadata(self, key: str) -> Optional[Dict]:
        row = self.conn.execute(
            "SELECT value FROM metadata WHERE key = ?",
            (key,),
        ).fetchone()
        if not row:
            return None
        return json.loads(row[0])

    def add_song(self, path: str, file_size: int, mtime: float, duration: float) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO songs(path, file_size, mtime, duration)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                file_size=excluded.file_size,
                mtime=excluded.mtime,
                duration=excluded.duration
            RETURNING id
            """,
            (path, file_size, mtime, duration),
        )
        row = cursor.fetchone()
        self._auto_commit()
        return int(row[0])

    def add_fingerprints(self, song_id: int, fingerprints: Sequence[Fingerprint]) -> None:
        self.conn.execute("DELETE FROM fingerprints WHERE song_id = ?", (song_id,))
        rows = [(fp.hash_value, song_id, fp.anchor_time) for fp in fingerprints]

        for batch in chunked(rows, INDEX.fingerprints_batch_size):
            self.conn.executemany(
                """
                INSERT INTO fingerprints(hash_value, song_id, anchor_time)
                VALUES (?, ?, ?)
                """,
                batch,
            )

        self.conn.execute(
            """
            UPDATE songs
            SET fingerprint_count = ?
            WHERE id = ?
            """,
            (len(fingerprints), song_id),
        )
        self._auto_commit()

    def add_song_result_batch(self, items: Sequence[Dict]) -> int:
        """
        Write multiple processed song results in one buffered DB pass.

        Each item must contain:
        - path
        - file_size
        - mtime
        - duration
        - fingerprints
        """
        if not items:
            return 0

        deduped_items = list({item["path"]: item for item in items}.values())
        paths = [item["path"] for item in deduped_items]
        song_rows = [
            (
                item["path"],
                int(item["file_size"]),
                float(item["mtime"]),
                float(item["duration"]),
            )
            for item in deduped_items
        ]

        managed_tx = not self.in_transaction
        try:
            preexisting_song_ids: List[int] = []
            for path_batch in chunked(paths, 800):
                placeholders = ",".join("?" for _ in path_batch)
                rows = self.conn.execute(
                    f"SELECT id FROM songs WHERE path IN ({placeholders})",
                    path_batch,
                ).fetchall()
                preexisting_song_ids.extend(int(row[0]) for row in rows)

            self.conn.executemany(
                """
                INSERT INTO songs(path, file_size, mtime, duration)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    file_size=excluded.file_size,
                    mtime=excluded.mtime,
                    duration=excluded.duration
                """,
                song_rows,
            )

            song_id_rows: List[Tuple[int, str]] = []
            for path_batch in chunked(paths, 800):
                placeholders = ",".join("?" for _ in path_batch)
                sql = f"""
                    SELECT id, path
                    FROM songs
                    WHERE path IN ({placeholders})
                """
                rows = self.conn.execute(sql, path_batch).fetchall()
                song_id_rows.extend((int(row[0]), row[1]) for row in rows)

            song_id_map = {path: song_id for song_id, path in song_id_rows}

            if preexisting_song_ids:
                for id_batch in chunked(preexisting_song_ids, 800):
                    placeholders = ",".join("?" for _ in id_batch)
                    sql = f"DELETE FROM fingerprints WHERE song_id IN ({placeholders})"
                    self.conn.execute(sql, id_batch)

            fingerprint_rows: List[Tuple[int, int, int]] = []
            count_rows: List[Tuple[int, int]] = []

            for item in deduped_items:
                song_id = song_id_map[item["path"]]
                fps = item["fingerprints"]
                count_rows.append((len(fps), song_id))
                fingerprint_rows.extend(
                    (hash_value, song_id, anchor_time)
                    for hash_value, anchor_time in _fingerprint_pairs(fps)
                )

            for batch in chunked(fingerprint_rows, INDEX.fingerprints_batch_size):
                self.conn.executemany(
                    """
                    INSERT INTO fingerprints(hash_value, song_id, anchor_time)
                    VALUES (?, ?, ?)
                    """,
                    batch,
                )

            self.conn.executemany(
                """
                UPDATE songs
                SET fingerprint_count = ?
                WHERE id = ?
                """,
                count_rows,
            )

            if managed_tx:
                self.conn.commit()
            return len(deduped_items)
        except Exception:
            if managed_tx and self.conn.in_transaction:
                self.conn.rollback()
            raise

    def remove_song_by_path(self, path: str) -> None:
        row = self.conn.execute(
            "SELECT id FROM songs WHERE path = ?",
            (path,),
        ).fetchone()
        if row:
            song_id = int(row[0])
            self.conn.execute("DELETE FROM fingerprints WHERE song_id = ?", (song_id,))
            self.conn.execute("DELETE FROM songs WHERE id = ?", (song_id,))
            self._auto_commit()

    def remove_missing_songs(self, existing_paths: Iterable[str]) -> int:
        existing = set(existing_paths)
        rows = self.conn.execute("SELECT path FROM songs").fetchall()
        db_paths = {row[0] for row in rows}
        to_delete = sorted(db_paths - existing)

        for path in to_delete:
            self.remove_song_by_path(path)

        return len(to_delete)

    def get_song_path(self, song_id: int) -> Optional[str]:
        row = self.conn.execute(
            "SELECT path FROM songs WHERE id = ?",
            (song_id,),
        ).fetchone()
        return row[0] if row else None

    def get_song_info_map(self) -> Dict[int, Dict]:
        rows = self.conn.execute(
            """
            SELECT id, path, duration, fingerprint_count
            FROM songs
            ORDER BY id
            """
        ).fetchall()
        return {
            int(row[0]): {
                "path": row[1],
                "duration": row[2],
                "fingerprint_count": row[3],
            }
            for row in rows
        }

    def get_song_records_by_path(self) -> Dict[str, Dict]:
        rows = self.conn.execute(
            """
            SELECT id, path, file_size, mtime, duration, fingerprint_count
            FROM songs
            """
        ).fetchall()
        return {
            row[1]: {
                "id": int(row[0]),
                "path": row[1],
                "file_size": int(row[2]) if row[2] is not None else None,
                "mtime": float(row[3]) if row[3] is not None else None,
                "duration": float(row[4]) if row[4] is not None else None,
                "fingerprint_count": int(row[5]) if row[5] is not None else 0,
            }
            for row in rows
        }

    def rebase_song_paths(self, old_root: Path, new_root: Path) -> int:
        old_root = resolve_path(old_root)
        new_root = resolve_path(new_root)
        rows = self.conn.execute("SELECT id, path FROM songs").fetchall()
        updates: List[Tuple[int, str]] = []

        for song_id, stored_path in rows:
            path = Path(stored_path)
            if not path.is_absolute():
                continue
            try:
                relative_path = resolve_path(path).relative_to(old_root)
            except ValueError:
                continue
            updates.append((int(song_id), str(new_root / relative_path)))

        if not updates:
            return 0

        self.begin()
        try:
            for song_id, _ in updates:
                self.conn.execute(
                    "UPDATE songs SET path = ? WHERE id = ?",
                    (f".music-id-rebase-{song_id}", song_id),
                )
            for song_id, new_path in updates:
                self.conn.execute(
                    "UPDATE songs SET path = ? WHERE id = ?",
                    (new_path, song_id),
                )
            self.commit()
        except Exception:
            self.rollback()
            raise
        return len(updates)

    def get_song_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM songs").fetchone()
        return int(row[0]) if row else 0

    def list_songs(
        self,
        search: str = "",
        sort_by: str = "path",
        descending: bool = False,
        limit: int = 500,
        offset: int = 0,
    ) -> Tuple[List[Dict], int]:
        sort_columns = {
            "path": "path",
            "duration": "duration",
            "fingerprint_count": "fingerprint_count",
            "file_size": "file_size",
        }
        order_col = sort_columns.get(sort_by, "path")
        direction = "DESC" if descending else "ASC"
        if order_col == "path":
            order_sql = f"LOWER(path) {direction}, id ASC"
        else:
            order_sql = f"COALESCE({order_col}, 0) {direction}, LOWER(path) ASC"

        needle = (search or "").strip()
        params: List[object] = []
        where_sql = ""
        if needle:
            escaped = needle.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where_sql = "WHERE LOWER(path) LIKE ? ESCAPE '\\'"
            params.append(f"%{escaped}%")

        total_row = self.conn.execute(
            f"SELECT COUNT(*) FROM songs {where_sql}",
            params,
        ).fetchone()
        total = int(total_row[0]) if total_row else 0

        safe_limit = max(1, min(int(limit), 2000))
        safe_offset = max(0, int(offset))
        rows = self.conn.execute(
            f"""
            SELECT id, path, file_size, mtime, duration, fingerprint_count
            FROM songs
            {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, safe_limit, safe_offset],
        ).fetchall()
        items = [
            {
                "id": int(r[0]),
                "path": r[1],
                "file_size": int(r[2]) if r[2] is not None else 0,
                "mtime": float(r[3]) if r[3] is not None else 0.0,
                "duration": float(r[4]) if r[4] is not None else 0.0,
                "fingerprint_count": int(r[5]) if r[5] is not None else 0,
            }
            for r in rows
        ]
        return items, total

    def get_fingerprint_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM fingerprints").fetchone()
        return int(row[0]) if row else 0

    def iter_query_hashes(
        self,
        hash_values: Iterable[int],
        chunk_size: int = 800,
        progress: Optional[Callable[[int, int], None]] = None,
        stop_event=None,
    ) -> Iterable[List[Tuple[int, int, int]]]:
        values = list(hash_values)
        if not values:
            return

        batches = list(chunked(values, chunk_size))
        total = len(batches)
        for index, batch in enumerate(batches, start=1):
            if stop_event is not None and stop_event.is_set():
                return
            placeholders = ",".join("?" for _ in batch)
            sql = f"""
                SELECT hash_value, song_id, anchor_time
                FROM fingerprints
                WHERE hash_value IN ({placeholders})
            """
            rows = self.conn.execute(sql, batch).fetchall()
            yield [(int(r[0]), int(r[1]), int(r[2])) for r in rows]
            if progress is not None:
                progress(index, total)

    def query_hashes(
        self,
        hash_values: Iterable[int],
        chunk_size: int = 800,
        progress: Optional[Callable[[int, int], None]] = None,
        stop_event=None,
    ) -> List[Tuple[int, int, int]]:
        all_rows: List[Tuple[int, int, int]] = []
        for batch_rows in self.iter_query_hashes(
            hash_values,
            chunk_size=chunk_size,
            progress=progress,
            stop_event=stop_event,
        ):
            all_rows.extend(batch_rows)
        return all_rows

    def fingerprint_rows_for_song(self, song_id: int) -> List[Tuple[int, int]]:
        rows = self.conn.execute(
            """
            SELECT hash_value, anchor_time
            FROM fingerprints
            WHERE song_id = ?
            """,
            (int(song_id),),
        ).fetchall()
        return [(int(row[0]), int(row[1])) for row in rows]

    def begin_bulk_load(self) -> None:
        """Stop maintaining the hash index while rows are appended.

        A full library is tens of millions of randomly ordered hashes. Updating
        that index on every insert cannot keep up with the worker processes, so
        they sit idle. The index is created again the next time the database is
        opened.
        """
        self.conn.execute("PRAGMA synchronous=OFF;")
        self.conn.execute("PRAGMA wal_autocheckpoint=0;")
        self.conn.execute("DROP INDEX IF EXISTS idx_fingerprints_hash;")
        self._auto_commit()

    def finish_bulk_load(self, rebuild_indexes: bool = True) -> None:
        if rebuild_indexes:
            self.ensure_indexes()
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchall()
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self._auto_commit()

    def prepare_for_atomic_replace(self) -> None:
        """Flush WAL contents and revert to DELETE mode before replacing the DB file."""
        if not self.in_transaction and self.conn.in_transaction:
            self.conn.commit()
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchall()
        self.conn.execute("PRAGMA journal_mode=DELETE;").fetchall()

    def merge_shard(self, shard_path: Path) -> int:
        """Copy one worker database into this index.

        The caller drops the hash index first. Song identities are remapped by
        path because each worker numbers its own rows.
        """
        self.conn.execute("ATTACH DATABASE ? AS shard", (str(shard_path),))
        try:
            count = int(self.conn.execute("SELECT COUNT(*) FROM shard.songs").fetchone()[0])
            self.conn.execute(
                "DELETE FROM songs WHERE path IN (SELECT path FROM shard.songs)"
            )
            self.conn.execute(
                """
                INSERT INTO songs(path, file_size, mtime, duration, fingerprint_count)
                SELECT path, file_size, mtime, duration, fingerprint_count
                FROM shard.songs
                """
            )
            self.conn.execute(
                """
                INSERT INTO fingerprints(hash_value, song_id, anchor_time)
                SELECT shard_fp.hash_value, main.id, shard_fp.anchor_time
                FROM shard.fingerprints AS shard_fp
                JOIN shard.songs AS shard_song ON shard_song.id = shard_fp.song_id
                JOIN songs AS main ON main.path = shard_song.path
                """
            )
            self._auto_commit()
            return count
        except Exception:
            if self.in_transaction or self.conn.in_transaction:
                self.rollback()
            raise
        finally:
            self.conn.execute("DETACH DATABASE shard")

    def optimize(self) -> None:
        self.conn.execute("ANALYZE;")
        self._auto_commit()