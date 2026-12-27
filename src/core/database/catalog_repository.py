"""Parameterized SQLite repository for pklz_catalog operations."""
from __future__ import annotations

from pathlib import Path
import json
import sqlite3
from typing import Sequence

from src.core.config.constants import SQLITE_IN_CLAUSE_CHUNK_SIZE
from src.core.config.models import (
    LibrarySourceRecord,
    LibrarySourceType,
    PklzCatalogEntry,
)
from src.core.database.connection import DatabaseError, DatabaseManager


class CatalogRepository:
    """Repository managing local acoustic database (.pklz) metadata records."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def upsert_entry(
        self,
        file_path: Path,
        prefix_label: str,
        batch_index: int = 1,
        track_count: int = 0,
        total_hashes: int = 0,
        file_size_bytes: int = 0,
        sha256_hash: str = "",
    ) -> PklzCatalogEntry:
        """Insert or update a .pklz catalog entry by its unique file_path."""
        resolved_path = file_path.resolve()
        file_path_str = str(resolved_path)
        file_name = resolved_path.name

        sql = """
        INSERT INTO pklz_catalog (
            file_path,
            file_name,
            prefix_label,
            batch_index,
            track_count,
            total_hashes,
            file_size_bytes,
            sha256_hash,
            created_at,
            updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
        ON CONFLICT(file_path) DO UPDATE SET
            file_name = excluded.file_name,
            prefix_label = excluded.prefix_label,
            batch_index = excluded.batch_index,
            track_count = excluded.track_count,
            total_hashes = excluded.total_hashes,
            file_size_bytes = excluded.file_size_bytes,
            sha256_hash = excluded.sha256_hash,
            updated_at = excluded.updated_at;
        """
        self._db.execute(
            sql,
            (
                file_path_str,
                file_name,
                prefix_label,
                batch_index,
                track_count,
                total_hashes,
                file_size_bytes,
                sha256_hash,
            ),
        )
        entry = self.get_by_path(resolved_path)
        if entry is None:
            raise DatabaseError(
                f"Failed to fetch upserted catalog entry for '{file_path_str}'")
        return entry

    def get_by_path(self, file_path: Path) -> PklzCatalogEntry | None:
        """Fetch a catalog entry by its file path."""
        resolved_path = str(file_path.resolve())
        sql = "SELECT * FROM pklz_catalog WHERE file_path = ?;"
        row = self._db.query_one(sql, (resolved_path,))
        if row is None:
            return None
        return self._row_to_entry(row)

    def list_entries(self, prefix_label: str | None = None) -> list[PklzCatalogEntry]:
        """List catalog entries, optionally filtered by prefix label, ordered alphabetically."""
        if prefix_label is not None:
            sql = "SELECT * FROM pklz_catalog WHERE prefix_label = ? ORDER BY file_name ASC;"
            rows = self._db.query_all(sql, (prefix_label,))
        else:
            sql = "SELECT * FROM pklz_catalog ORDER BY file_name ASC;"
            rows = self._db.query_all(sql)
        return [self._row_to_entry(r) for r in rows]

    def delete_by_path(self, file_path: Path) -> bool:
        """Delete an entry by its file path. Returns True if an entry was removed."""
        resolved_path = str(file_path.resolve())
        sql = "DELETE FROM pklz_catalog WHERE file_path = ?;"
        cursor = self._db.execute(sql, (resolved_path,))
        return cursor.rowcount > 0

    def delete_by_paths(self, file_paths: Sequence[Path]) -> int:
        """Delete multiple entries by their file paths in chunked batches. Returns count of deleted entries."""
        if not file_paths:
            return 0
        resolved_paths = [str(p.resolve()) for p in file_paths]
        total_deleted = 0
        with self._db.transaction() as conn:
            for start in range(0, len(resolved_paths), SQLITE_IN_CLAUSE_CHUNK_SIZE):
                chunk = resolved_paths[start : start + SQLITE_IN_CLAUSE_CHUNK_SIZE]
                placeholders = ",".join("?" for _ in chunk)
                sql = f"DELETE FROM pklz_catalog WHERE file_path IN ({placeholders});"
                cursor = conn.execute(sql, tuple(chunk))
                total_deleted += cursor.rowcount
        return total_deleted

    # ------------------- Library Sources CRUD -------------------

    def upsert_source(
        self,
        source_path: Path,
        source_type: LibrarySourceType,
        is_builtin: bool = False,
    ) -> LibrarySourceRecord:
        """Insert or update a library source by its unique resolved source_path."""
        resolved_path = source_path.resolve()
        source_path_str = str(resolved_path)
        type_value = LibrarySourceType(source_type).value
        builtin_int = 1 if is_builtin else 0

        sql = """
        INSERT INTO library_sources (
            source_path,
            source_type,
            is_builtin,
            created_at,
            updated_at
        )
        VALUES (?, ?, ?, datetime('now'), datetime('now'))
        ON CONFLICT(source_path) DO UPDATE SET
            source_type = excluded.source_type,
            is_builtin = excluded.is_builtin,
            updated_at = excluded.updated_at;
        """
        self._db.execute(sql, (source_path_str, type_value, builtin_int))
        record = self.get_source_by_path(resolved_path)
        if record is None:
            raise DatabaseError(
                f"Failed to fetch upserted library source for '{source_path_str}'"
            )
        return record

    def set_builtin_source(self, db_dir: Path) -> LibrarySourceRecord:
        """Atomically set db_dir as the sole built-in folder source, promoting an existing external folder if present."""
        resolved_path = db_dir.resolve()
        source_path_str = str(resolved_path)

        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE library_sources
                SET is_builtin = 0, updated_at = datetime('now')
                WHERE is_builtin = 1;
                """
            )
            conn.execute(
                """
                INSERT INTO library_sources (
                    source_path,
                    source_type,
                    is_builtin,
                    created_at,
                    updated_at
                )
                VALUES (?, 'folder', 1, datetime('now'), datetime('now'))
                ON CONFLICT(source_path) DO UPDATE SET
                    source_type = 'folder',
                    is_builtin = 1,
                    updated_at = datetime('now');
                """,
                (source_path_str,),
            )

        record = self.get_source_by_path(resolved_path)
        if record is None:
            raise DatabaseError(
                f"Failed to fetch built-in library source for '{source_path_str}'"
            )
        return record

    def list_sources(
        self, source_type: LibrarySourceType | None = None
    ) -> list[LibrarySourceRecord]:
        """List registered library sources (built-in first, then alphabetically by path)."""
        if source_type is not None:
            type_value = LibrarySourceType(source_type).value
            sql = """
            SELECT * FROM library_sources
            WHERE source_type = ?
            ORDER BY is_builtin DESC, source_path ASC;
            """
            rows = self._db.query_all(sql, (type_value,))
        else:
            sql = """
            SELECT * FROM library_sources
            ORDER BY is_builtin DESC, source_path ASC;
            """
            rows = self._db.query_all(sql)
        return [self._row_to_source(r) for r in rows]

    def get_source_by_path(self, source_path: Path) -> LibrarySourceRecord | None:
        """Fetch a library source by its resolved path."""
        resolved_path = str(source_path.resolve())
        sql = "SELECT * FROM library_sources WHERE source_path = ?;"
        row = self._db.query_one(sql, (resolved_path,))
        if row is None:
            return None
        return self._row_to_source(row)

    def delete_source_by_path(self, source_path: Path) -> bool:
        """Delete a library source by its resolved path. Returns True if a row was removed."""
        resolved_path = str(source_path.resolve())
        sql = "DELETE FROM library_sources WHERE source_path = ?;"
        cursor = self._db.execute(sql, (resolved_path,))
        return cursor.rowcount > 0

    def commit_library_copy(
        self,
        *,
        file_path: Path,
        prefix_label: str,
        batch_index: int,
        track_count: int,
        total_hashes: int,
        file_size_bytes: int,
        sha256_hash: str,
        track_names: Sequence[str] = (),
        replace_standalone_source_path: Path | None = None,
    ) -> PklzCatalogEntry:
        """Atomically index a built-in library copy and optionally remove its replaced standalone file link."""
        resolved_dest = file_path.resolve()
        dest_str = str(resolved_dest)
        dest_name = resolved_dest.name

        upsert_entry_sql = """
        INSERT INTO pklz_catalog (
            file_path,
            file_name,
            prefix_label,
            batch_index,
            track_count,
            total_hashes,
            file_size_bytes,
            sha256_hash,
            created_at,
            updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
        ON CONFLICT(file_path) DO UPDATE SET
            file_name = excluded.file_name,
            prefix_label = excluded.prefix_label,
            batch_index = excluded.batch_index,
            track_count = excluded.track_count,
            total_hashes = excluded.total_hashes,
            file_size_bytes = excluded.file_size_bytes,
            sha256_hash = excluded.sha256_hash,
            updated_at = excluded.updated_at;
        """
        upsert_cache_sql = """
        INSERT INTO pklz_track_cache (catalog_id, track_names_json, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(catalog_id) DO UPDATE SET
            track_names_json = excluded.track_names_json,
            updated_at = excluded.updated_at;
        """

        with self._db.transaction() as conn:
            conn.execute(
                upsert_entry_sql,
                (
                    dest_str,
                    dest_name,
                    prefix_label,
                    batch_index,
                    track_count,
                    total_hashes,
                    file_size_bytes,
                    sha256_hash,
                ),
            )
            row = conn.execute(
                "SELECT id FROM pklz_catalog WHERE file_path = ?;",
                (dest_str,),
            ).fetchone()
            if row is None:
                raise DatabaseError(
                    f"Failed to fetch copied catalog entry for '{dest_str}'"
                )
            catalog_id = int(row["id"])

            if track_names:
                payload = json.dumps(
                    [str(n) for n in track_names], ensure_ascii=False
                )
                conn.execute(upsert_cache_sql, (catalog_id, payload))

            if replace_standalone_source_path is not None:
                old_str = str(replace_standalone_source_path.resolve())
                conn.execute(
                    "DELETE FROM library_sources WHERE source_path = ? AND source_type = 'file';",
                    (old_str,),
                )
                conn.execute(
                    "DELETE FROM pklz_catalog WHERE file_path = ?;",
                    (old_str,),
                )

        entry = self.get_by_path(resolved_dest)
        if entry is None:
            raise DatabaseError(
                f"Failed to fetch committed library copy for '{dest_str}'"
            )
        return entry

    def upsert_track_cache(
        self,
        catalog_id: int,
        track_names: Sequence[str],
    ) -> None:
        """Insert or update the cached track name list for a pklz_catalog row."""
        payload = json.dumps([str(n) for n in track_names], ensure_ascii=False)
        sql = """
        INSERT INTO pklz_track_cache (catalog_id, track_names_json, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(catalog_id) DO UPDATE SET
            track_names_json = excluded.track_names_json,
            updated_at = excluded.updated_at;
        """
        self._db.execute(sql, (catalog_id, payload))

    def get_track_cache(
        self, file_path: Path, *, resolve_path: bool = True
    ) -> tuple[int, list[str]] | None:
        """Fetch (file_size_bytes, track_names) from SQLite cache for file_path, or None."""
        lookup_path = str(file_path.resolve()) if resolve_path else str(file_path)
        sql = """
        SELECT c.file_size_bytes, t.track_names_json
        FROM pklz_catalog c
        INNER JOIN pklz_track_cache t ON t.catalog_id = c.id
        WHERE c.file_path = ?;
        """
        row = self._db.query_one(sql, (lookup_path,))
        if row is None:
            return None
        try:
            parsed = json.loads(str(row["track_names_json"]))
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed, list):
            return None
        return int(row["file_size_bytes"]), [str(n) for n in parsed]

    # ------------------- Private Row Mapping Helpers -------------------

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> PklzCatalogEntry:
        return PklzCatalogEntry(
            id=int(row["id"]),
            file_path=Path(str(row["file_path"])),
            file_name=str(row["file_name"]),
            prefix_label=str(row["prefix_label"]),
            batch_index=int(row["batch_index"]),
            track_count=int(row["track_count"]),
            total_hashes=int(row["total_hashes"]),
            file_size_bytes=int(row["file_size_bytes"]),
            sha256_hash=str(row["sha256_hash"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_source(row: sqlite3.Row) -> LibrarySourceRecord:
        return LibrarySourceRecord(
            id=int(row["id"]),
            source_path=Path(str(row["source_path"])),
            source_type=LibrarySourceType(str(row["source_type"])),
            is_builtin=bool(int(row["is_builtin"])),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
