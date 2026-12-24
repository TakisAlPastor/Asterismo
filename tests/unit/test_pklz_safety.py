"""Unit tests for safe .pklz deserialization and HashTable unpickling hardening."""

from __future__ import annotations

import gzip
import io
import logging
import pickle
import tracemalloc
import warnings
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from src.core.config.constants import (
    NUMPY_CORE_LEGACY_PREFIX,
    NUMPY_CORE_MODERN_PREFIX,
)
from src.core.config.models import MatchOptions
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.fingerprinter.audfprint import hash_table as pkg_hash_table
from src.core.fingerprinter.builder import (
    FingerprintBuilderError,
    FingerprintBuilderService,
    ensure_audfprint_importable,
)
from src.core.fingerprinter.catalog_service import (
    CatalogService,
    CatalogServiceError,
)
from src.core.matcher.local_matcher import (
    LocalMatcherError,
    LocalMatcherService,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner


@pytest.fixture(scope="module")
def bare_hash_table() -> object:
    """Import and return the bare vendored hash_table module once per module."""
    ensure_audfprint_importable()
    import hash_table as _bare_hash_table  # type: ignore[import-not-found]

    return _bare_hash_table


def _write_gzip_bytes(path: Path, payload: bytes) -> Path:
    """Write raw pickle bytes into a gzip-compressed .pklz file."""
    with gzip.open(path, "wb") as fh:
        fh.write(payload)
    return path


def _make_populated_hash_table(module_obj: object) -> object:
    """Create a small populated HashTable instance for round-trip tests."""
    ht = module_obj.HashTable(hashbits=6, depth=4, maxtime=1024)
    ht.store("Track Alpha", [(10, 12), (25, 33), (40, 5)])
    ht.store("Track Beta", [(5, 12), (18, 44)])
    ht.params["samplerate"] = 11025
    return ht


def _global_reduce_payload(module: str, name: str, arg: str = "echo blocked") -> bytes:
    """Build a protocol-0 pickle stream that invokes module.name(arg) via REDUCE."""
    return f"c{module}\n{name}\n(V{arg}\ntR.".encode("ascii")


def _newobj_with_args_payload(module: str, name: str, arg: str = "/nonexistent.pklz") -> bytes:
    """Build a protocol-2 pickle stream invoking NEWOBJ with positional args."""
    return b"\x80\x02" + f"c{module}\n{name}\n(V{arg}\nt".encode("ascii") + b"\x81."


def _newobj_ex_with_kwargs_payload(module: str, name: str) -> bytes:
    """Build a protocol-4 pickle stream invoking NEWOBJ_EX with keyword args."""
    # PROTO 4, SHORT_BINUNICODE module, SHORT_BINUNICODE name, STACK_GLOBAL,
    # EMPTY_TUPLE, EMPTY_DICT, SHORT_BINUNICODE 'hashbits', BININT1 30, SETITEM,
    # NEWOBJ_EX, STOP
    mod_b = module.encode("utf-8")
    name_b = name.encode("utf-8")
    key_b = b"hashbits"
    return (
        b"\x80\x04"
        + b"\x8c" + bytes([len(mod_b)]) + mod_b
        + b"\x8c" + bytes([len(name_b)]) + name_b
        + b"\x93"  # STACK_GLOBAL
        + b")"     # EMPTY_TUPLE
        + b"}"     # EMPTY_DICT
        + b"\x8c" + bytes([len(key_b)]) + key_b
        + b"K\x1e" # BININT1 30
        + b"s"     # SETITEM
        + b"\x92"  # NEWOBJ_EX
        + b"."     # STOP
    )


def _reconstructor_hashtable_base_payload(state: str | None) -> bytes:
    """Build a protocol-0 stream calling copy_reg._reconstructor(HashTable, HashTable, state)."""
    state_op = "N" if state is None else f"V{state}\n"
    return (
        "ccopy_reg\n_reconstructor\n"
        "(chash_table\nHashTable\n"
        "chash_table\nHashTable\n"
        f"{state_op}"
        "tR."
    ).encode("ascii")


def _empty_hashtable_shell_payload() -> bytes:
    """Build a protocol-2 stream creating an unpopulated HashTable shell via NEWOBJ."""
    return b"\x80\x02chash_table\nHashTable\n)\x81."


def _partial_hashtable_shell_payload(state_dict: dict) -> bytes:
    """Build a protocol-2 stream creating a HashTable shell with a custom __dict__."""
    # NEWOBJ with empty args, then push pickled state_dict (strip PROTO 2 and STOP), then BUILD
    dict_bytes = pickle.dumps(state_dict, protocol=2)
    assert dict_bytes.startswith(b"\x80\x02") and dict_bytes.endswith(b".")
    dict_body = dict_bytes[2:-1]
    return b"\x80\x02chash_table\nHashTable\n)\x81" + dict_body + b"b."


class TestUnpicklerAllowlistSecurity:
    """Verify _NumpyCoreCompatUnpickler blocks disallowed globals and constructor abuse."""

    @pytest.mark.parametrize(
        ("module", "name"),
        [
            ("os", "system"),
            ("posix", "system"),
            ("nt", "system"),
            ("subprocess", "Popen"),
            ("builtins", "eval"),
            ("builtins", "getattr"),
        ],
    )
    def test_disallowed_globals_rejected_without_execution(
        self,
        tmp_path: Path,
        module: str,
        name: str,
    ) -> None:
        payload = _global_reduce_payload(module, name)
        pklz_path = _write_gzip_bytes(tmp_path / f"malicious_{module}_{name}.pklz", payload)

        with patch("os.system", side_effect=AssertionError("os.system executed")):
            with patch("subprocess.Popen", side_effect=AssertionError("Popen executed")):
                ht = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
                with pytest.raises(pickle.UnpicklingError, match="Disallowed pickle global"):
                    ht.load_pkl(str(pklz_path))

    def test_crafted_reduce_attempting_hashtable_init_is_rejected(self, tmp_path: Path) -> None:
        payload = _global_reduce_payload("hash_table", "HashTable", arg="/nonexistent/evil.pklz")
        pklz_path = _write_gzip_bytes(tmp_path / "reduce_ht.pklz", payload)

        ht = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        with patch.object(
            pkg_hash_table.HashTable,
            "__init__",
            side_effect=AssertionError("HashTable.__init__ must not run during unpickling"),
        ):
            with pytest.raises(pickle.UnpicklingError):
                ht.load_pkl(str(pklz_path))

    def test_crafted_newobj_with_args_is_rejected(self, tmp_path: Path) -> None:
        payload = _newobj_with_args_payload("hash_table", "HashTable", arg="/nonexistent/evil.pklz")
        pklz_path = _write_gzip_bytes(tmp_path / "newobj_args_ht.pklz", payload)

        ht = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        with patch.object(
            pkg_hash_table.HashTable,
            "__init__",
            side_effect=AssertionError("HashTable.__init__ must not run during unpickling"),
        ):
            with pytest.raises(pickle.UnpicklingError):
                ht.load_pkl(str(pklz_path))

    def test_crafted_newobj_ex_with_kwargs_is_rejected(self, tmp_path: Path) -> None:
        payload = _newobj_ex_with_kwargs_payload("hash_table", "HashTable")
        pklz_path = _write_gzip_bytes(tmp_path / "newobj_ex_ht.pklz", payload)

        ht = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        with patch.object(
            pkg_hash_table.HashTable,
            "__init__",
            side_effect=AssertionError("HashTable.__init__ must not run during unpickling"),
        ):
            with pytest.raises(pickle.UnpicklingError):
                ht.load_pkl(str(pklz_path))

    @pytest.mark.parametrize("state", ["/nonexistent/evil.pklz", None])
    def test_crafted_copy_reg_reconstructor_with_hashtable_base_is_rejected(
        self,
        tmp_path: Path,
        state: str | None,
    ) -> None:
        payload = _reconstructor_hashtable_base_payload(state)
        pklz_path = _write_gzip_bytes(tmp_path / "reconstructor_ht.pklz", payload)

        ht = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        with patch.object(
            pkg_hash_table.HashTable,
            "__init__",
            side_effect=AssertionError("HashTable.__init__ must not run during unpickling"),
        ):
            with pytest.raises(pickle.UnpicklingError):
                ht.load_pkl(str(pklz_path))


class TestLoadPklPreMutationValidation:
    """Verify HashTable.load_pkl rejects non-HashTable roots and incomplete shells safely."""

    @pytest.mark.parametrize(
        "root_obj",
        [
            {"not": "a hash table"},
            np.zeros((2, 2), dtype=np.uint32),
            ["list", "root"],
        ],
    )
    def test_non_hashtable_root_rejected_without_mutating_self(
        self,
        tmp_path: Path,
        root_obj: object,
    ) -> None:
        payload = pickle.dumps(root_obj, protocol=4)
        pklz_path = _write_gzip_bytes(tmp_path / "non_ht_root.pklz", payload)

        ht = pkg_hash_table.HashTable(hashbits=5, depth=3, maxtime=128)
        ht.store("Original Track", [(1, 2)])
        ht.params["origin"] = "sentinel"

        with pytest.raises(pickle.UnpicklingError):
            ht.load_pkl(str(pklz_path))

        assert ht.hashbits == 5
        assert ht.depth == 3
        assert ht.names == ["Original Track"]
        assert ht.params == {"origin": "sentinel"}

    def test_empty_hashtable_shell_rejected_without_mutating_self(self, tmp_path: Path) -> None:
        pklz_path = _write_gzip_bytes(tmp_path / "empty_shell.pklz", _empty_hashtable_shell_payload())

        ht = pkg_hash_table.HashTable(hashbits=5, depth=3, maxtime=128)
        ht.store("Original Track", [(1, 2)])

        with pytest.raises(pickle.UnpicklingError):
            ht.load_pkl(str(pklz_path))

        assert ht.hashbits == 5
        assert ht.depth == 3
        assert ht.names == ["Original Track"]

    @pytest.mark.parametrize(
        "mutated_field,bad_value",
        [
            ("hashesperid", None),  # missing required attribute
            ("table", None),        # missing required attribute
            ("ht_version", True),   # bool must be rejected even though isinstance(True, int)
            ("params", "not-a-dict"),
        ],
    )
    def test_partial_or_malformed_hashtable_shell_rejected_without_mutating_self(
        self,
        tmp_path: Path,
        mutated_field: str,
        bad_value: object,
    ) -> None:
        valid_state = {
            "ht_version": pkg_hash_table.HT_VERSION,
            "params": {"k": "v"},
            "hashbits": 9,
            "depth": 7,
            "maxtimebits": 14,
            "table": np.zeros((1 << 4, 2), dtype=np.uint32),
            "counts": np.zeros(1 << 4, dtype=np.int32),
            "names": ["Partial"],
            "hashesperid": np.zeros(1, dtype=np.uint32),
        }
        if bad_value is None:
            del valid_state[mutated_field]
        else:
            valid_state[mutated_field] = bad_value

        payload = _partial_hashtable_shell_payload(valid_state)
        pklz_path = _write_gzip_bytes(tmp_path / f"partial_{mutated_field}.pklz", payload)

        ht = pkg_hash_table.HashTable(hashbits=5, depth=3, maxtime=128)
        ht.store("Original Track", [(1, 2)])
        ht.params["origin"] = "sentinel"

        with pytest.raises(pickle.UnpicklingError):
            ht.load_pkl(str(pklz_path))

        # Verify self was NOT partially mutated before validation failed
        assert ht.hashbits == 5
        assert ht.depth == 3
        assert ht.names == ["Original Track"]
        assert ht.params == {"origin": "sentinel"}


class TestValidPklzCompatibility:
    """Verify valid .pklz archives remain compatible across protocols, NumPy prefixes, and imports."""

    @pytest.mark.parametrize("protocol", [0, 2, 4, 5])
    def test_valid_hashtable_roundtrip_across_pickle_protocols(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        protocol: int,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        payload = pickle.dumps(source_ht, protocol=protocol)
        pklz_path = _write_gzip_bytes(tmp_path / f"valid_proto_{protocol}.pklz", payload)

        loaded = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        loaded.load_pkl(str(pklz_path))

        assert loaded.names == source_ht.names
        assert loaded.params == source_ht.params
        assert loaded.ht_version == source_ht.ht_version
        assert np.array_equal(loaded.table, source_ht.table)
        assert np.array_equal(loaded.counts, source_ht.counts)
        assert np.array_equal(loaded.hashesperid, source_ht.hashesperid)
        assert len(loaded.retrieve("Track Alpha")) == 3

    @pytest.mark.parametrize(
        "target_prefix",
        [NUMPY_CORE_LEGACY_PREFIX, NUMPY_CORE_MODERN_PREFIX],
    )
    def test_valid_hashtable_with_numpy_1x_and_2x_prefixes_emits_zero_deprecation_warnings(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        target_prefix: str,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        raw = pickle.dumps(source_ht, protocol=2)
        legacy_b = NUMPY_CORE_LEGACY_PREFIX.encode("ascii")
        modern_b = NUMPY_CORE_MODERN_PREFIX.encode("ascii")

        if target_prefix == NUMPY_CORE_LEGACY_PREFIX:
            rewritten = raw.replace(modern_b, legacy_b)
        else:
            rewritten = raw.replace(legacy_b, modern_b)

        pklz_path = _write_gzip_bytes(tmp_path / f"numpy_prefix_{target_prefix}.pklz", rewritten)
        loaded = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)

        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always", DeprecationWarning)
            loaded.load_pkl(str(pklz_path))

        numpy_core_warnings = [
            w for w in recorded
            if issubclass(w.category, DeprecationWarning)
            and NUMPY_CORE_LEGACY_PREFIX in str(w.message)
        ]
        assert numpy_core_warnings == []
        assert loaded.names == source_ht.names
        assert np.array_equal(loaded.table, source_ht.table)

    @pytest.mark.parametrize(
        "encoded_module",
        ["hash_table", "src.core.fingerprinter.audfprint.hash_table"],
    )
    def test_dual_import_module_identities_load_cleanly_from_both_callers(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        encoded_module: str,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        raw = pickle.dumps(source_ht, protocol=2)
        if encoded_module != "hash_table":
            # Rewrite protocol-2 GLOBAL opcode: c<module>\nHashTable\n
            raw = raw.replace(
                b"chash_table\nHashTable\n",
                f"c{encoded_module}\nHashTable\n".encode("ascii"),
            )
            assert encoded_module.encode("ascii") in raw

        pklz_path = _write_gzip_bytes(tmp_path / f"dual_{encoded_module.replace('.', '_')}.pklz", raw)

        # Load via bare module caller
        bare_loaded = bare_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        bare_loaded.load_pkl(str(pklz_path))
        assert bare_loaded.names == source_ht.names
        assert np.array_equal(bare_loaded.table, source_ht.table)

        # Load via package module caller
        pkg_loaded = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        pkg_loaded.load_pkl(str(pklz_path))
        assert pkg_loaded.names == source_ht.names
        assert np.array_equal(pkg_loaded.table, source_ht.table)


class _FalsyBytesStream(io.BytesIO):
    """File-like stream whose truthiness is False to verify `is not None` checks."""

    def __bool__(self) -> bool:
        return False


class TestDeterministicGzipHandleClosure:
    """Verify HashTable.save() and load_pkl() close gzip handles deterministically."""

    def test_save_closes_gzip_handle_on_success_and_failure(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        ht = _make_populated_hash_table(bare_hash_table)
        pklz_path = tmp_path / "saved_close.pklz"
        opened_handles: list[gzip.GzipFile] = []
        real_gzip_open = bare_hash_table.gzip.open

        def tracking_open(*args, **kwargs):
            fh = real_gzip_open(*args, **kwargs)
            opened_handles.append(fh)
            return fh

        # Success path: handle closed immediately and file readable/unlinkable
        with patch.object(bare_hash_table.gzip, "open", side_effect=tracking_open):
            ht.save(str(pklz_path))

        assert len(opened_handles) == 1
        assert opened_handles[0].closed is True

        # File must be flushed and immediately loadable, then replaceable/unlinkable
        reloaded = bare_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        reloaded.load_pkl(str(pklz_path))
        assert reloaded.names == ht.names
        pklz_path.unlink()
        assert not pklz_path.exists()

        # Failure path: handle still closed even if pickle.dump raises
        fail_path = tmp_path / "saved_fail.pklz"
        with patch.object(bare_hash_table.gzip, "open", side_effect=tracking_open):
            with patch.object(bare_hash_table.pickle, "dump", side_effect=RuntimeError("dump boom")):
                with pytest.raises(RuntimeError, match="dump boom"):
                    ht.save(str(fail_path))

        assert len(opened_handles) == 2
        assert opened_handles[1].closed is True

    def test_load_pkl_closes_gzip_handle_on_success_and_failure(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        valid_path = _write_gzip_bytes(tmp_path / "valid_close.pklz", pickle.dumps(source_ht, protocol=4))
        bad_path = _write_gzip_bytes(tmp_path / "bad_close.pklz", _global_reduce_payload("os", "system"))

        opened_handles: list[gzip.GzipFile] = []
        real_gzip_open = bare_hash_table.gzip.open

        def tracking_open(*args, **kwargs):
            fh = real_gzip_open(*args, **kwargs)
            opened_handles.append(fh)
            return fh

        ht = bare_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        with patch.object(bare_hash_table.gzip, "open", side_effect=tracking_open):
            ht.load_pkl(str(valid_path))
        assert len(opened_handles) == 1
        assert opened_handles[0].closed is True

        with patch.object(bare_hash_table.gzip, "open", side_effect=tracking_open):
            with pytest.raises(pickle.UnpicklingError):
                ht.load_pkl(str(bad_path))
        assert len(opened_handles) == 2
        assert opened_handles[1].closed is True
        bad_path.unlink()
        assert not bad_path.exists()

    def test_caller_supplied_file_object_remains_open_even_when_falsy(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        ht = _make_populated_hash_table(bare_hash_table)
        stream = _FalsyBytesStream()
        unused_path = str(tmp_path / "unused.pklz")

        ht.save(unused_path, file_object=stream)
        assert stream.closed is False
        assert not (tmp_path / "unused.pklz").exists()

        stream.seek(0)
        loaded = bare_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        loaded.load_pkl(unused_path, file_object=stream)
        assert stream.closed is False
        assert loaded.names == ht.names
        assert np.array_equal(loaded.table, ht.table)


class TestPklzConsumerGracefulRejection:
    """Verify core .pklz consumers translate unpickling rejections into domain errors."""

    def test_fingerprint_builder_inspect_pklz_rejects_crafted_archive(
        self,
        tmp_path: Path,
    ) -> None:
        bad_pklz = _write_gzip_bytes(
            tmp_path / "crafted.pklz",
            _global_reduce_payload("os", "system"),
        )
        builder = FingerprintBuilderService(
            runner=SilentProcessRunner(),
            locator=BinaryLocator(),
        )

        with patch("os.system", side_effect=AssertionError("os.system executed")):
            with pytest.raises(FingerprintBuilderError, match="Disallowed pickle global"):
                builder.inspect_pklz(bad_pklz, compute_sha256=False)

    def test_catalog_service_reconcile_and_track_names_isolate_crafted_archive(
        self,
        memory_db: DatabaseManager,
        tmp_path: Path,
        bare_hash_table: object,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        valid_pklz = tmp_path / "valid_pack-1.pklz"
        ht = _make_populated_hash_table(bare_hash_table)
        ht.save(str(valid_pklz))

        bad_pklz = _write_gzip_bytes(
            tmp_path / "malicious_pack-1.pklz",
            _global_reduce_payload("os", "system"),
        )

        catalog_repo = CatalogRepository(memory_db)
        catalog_service = CatalogService(catalog_repo=catalog_repo)

        with caplog.at_level(logging.WARNING):
            with patch("os.system", side_effect=AssertionError("os.system executed")):
                result = catalog_service.reconcile_directory(tmp_path)

        assert result.discovered_files == 2
        assert result.new_or_updated == 1
        assert [p.resolve() for p in result.failed_files] == [bad_pklz.resolve()]
        entries = catalog_service.list_catalog()
        assert len(entries) == 1
        assert entries[0].file_path.resolve() == valid_pklz.resolve()
        assert any("malicious_pack-1.pklz" in rec.message for rec in caplog.records)
        # Valid database has cached track names; crafted archive has no cache row
        assert catalog_repo.get_track_cache(valid_pklz) == (
            valid_pklz.stat().st_size,
            ["Track Alpha", "Track Beta"],
        )
        assert catalog_repo.get_track_cache(bad_pklz) is None

        with patch("os.system", side_effect=AssertionError("os.system executed")):
            with pytest.raises(CatalogServiceError, match="Disallowed pickle global"):
                catalog_service.get_database_track_names(bad_pklz)
        assert catalog_repo.get_track_cache(bad_pklz) is None

    def test_local_matcher_rejects_crafted_archive_and_continues_candidate_scan(
        self,
        memory_db: DatabaseManager,
        tmp_path: Path,
        bare_hash_table: object,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        valid_pklz = tmp_path / "valid_db.pklz"
        ht = bare_hash_table.HashTable(hashbits=8, depth=8)
        sample_pairs = [(10 + i * 3, 20 + i * 7) for i in range(6)]
        ht.store("Valid Reference Track", sample_pairs)
        ht.save(str(valid_pklz))

        bad_pklz = _write_gzip_bytes(
            tmp_path / "crafted_db.pklz",
            _global_reduce_payload("os", "system"),
        )
        dummy_audio = tmp_path / "candidate.wav"
        dummy_audio.write_bytes(b"RIFF")

        query_hashes = np.array(sample_pairs, dtype=np.int32)

        candidate_repo = CandidateRepository(memory_db)
        candidate = candidate_repo.upsert_candidate(
            dummy_audio,
            "candidate.wav",
            "candidate.wav",
            dummy_audio.stat().st_size,
        )
        local_matcher = LocalMatcherService(candidate_repo=candidate_repo)

        with patch("os.system", side_effect=AssertionError("os.system executed")):
            with pytest.raises(LocalMatcherError, match="Disallowed pickle global"):
                local_matcher.match_hashes_against_database(
                    query_hashes=query_hashes,
                    database_path=bad_pklz,
                    candidate_id=1,
                    min_aligned_hashes=3,
                )

        with caplog.at_level(logging.WARNING):
            with patch("os.system", side_effect=AssertionError("os.system executed")):
                with patch.object(local_matcher, "extract_hashes", return_value=query_hashes):
                    scan_result = local_matcher.match_single_candidate(
                        candidate=candidate,
                        target_databases=[bad_pklz, valid_pklz],
                        options=MatchOptions(min_aligned_hashes=3),
                        persist=False,
                    )

        assert scan_result.databases_searched == 2
        assert len(scan_result.matches) == 1
        assert scan_result.matches[0].matched_track == "Valid Reference Track"
        assert any("crafted_db.pklz" in rec.message for rec in caplog.records)


class TestFastGzipAndRawIntermediatePklz:
    """Verify fast gzip level-2 default and compresslevel=0 raw intermediates."""

    def test_save_defaults_to_gzip_compresslevel_2_and_is_standard_gzip(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        ht = _make_populated_hash_table(bare_hash_table)
        pklz_path = tmp_path / "fast_default.pklz"
        captured_kwargs: list[dict[str, object]] = []
        real_gzip_open = bare_hash_table.gzip.open

        def tracking_gzip_open(*args, **kwargs):
            captured_kwargs.append(dict(kwargs))
            return real_gzip_open(*args, **kwargs)

        with patch.object(bare_hash_table.gzip, "open", side_effect=tracking_gzip_open):
            ht.save(str(pklz_path))

        assert len(captured_kwargs) == 1
        assert captured_kwargs[0].get("compresslevel") == 2
        raw_bytes = pklz_path.read_bytes()
        assert raw_bytes[:2] == b"\x1f\x8b"

        # Must remain readable by standard gzip.open and HashTable.load_pkl
        with gzip.open(pklz_path, "rb") as gz_fh:
            assert len(gz_fh.read()) > 0
        reloaded = bare_hash_table.HashTable(str(pklz_path))
        assert reloaded.names == ht.names
        assert np.array_equal(reloaded.table, ht.table)

    def test_save_compresslevel_zero_writes_raw_pickle_roundtrip_and_propagates_errors(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        ht = _make_populated_hash_table(bare_hash_table)
        raw_path = tmp_path / "intermediate.part1.pklz"

        ht.save(str(raw_path), compresslevel=0)
        assert raw_path.read_bytes()[:2] != b"\x1f\x8b"

        # Auto-detection loads raw uncompressed pickle cleanly
        reloaded = bare_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        reloaded.load_pkl(str(raw_path))
        assert reloaded.names == ht.names
        assert np.array_equal(reloaded.table, ht.table)
        assert np.array_equal(reloaded.counts, ht.counts)
        raw_path.unlink()
        assert not raw_path.exists()

        # Failure path propagates error cleanly and leaves no open lock on file
        fail_raw = tmp_path / "fail_raw.pklz"
        with patch.object(bare_hash_table.pickle, "dump", side_effect=RuntimeError("raw boom")):
            with pytest.raises(RuntimeError, match="raw boom"):
                ht.save(str(fail_raw), compresslevel=0)
        if fail_raw.exists():
            fail_raw.unlink()
        assert not fail_raw.exists()

    def test_load_pkl_raw_uncompressed_enforces_allowlist_and_releases_file(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        raw_bad = tmp_path / "crafted_raw.pklz"
        raw_bad.write_bytes(_global_reduce_payload("os", "system"))
        assert raw_bad.read_bytes()[:2] != b"\x1f\x8b"

        ht = bare_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        with patch("os.system", side_effect=AssertionError("os.system executed")):
            with pytest.raises(pickle.UnpicklingError, match="Disallowed pickle global"):
                ht.load_pkl(str(raw_bad))

        raw_bad.unlink()
        assert not raw_bad.exists()


class _RecordingGzipStream:
    """Spy wrapper around a real gzip.GzipFile to record read/readinto sizes and closure."""

    def __init__(self, inner: gzip.GzipFile) -> None:
        self._inner = inner
        self.read_sizes: list[int | None] = []
        self.readinto_sizes: list[int] = []
        self.readline_calls: int = 0

    @property
    def closed(self) -> bool:
        return self._inner.closed

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self._inner.read(size)

    def readinto(self, b: bytearray | memoryview) -> int:
        with memoryview(b) as view:
            self.readinto_sizes.append(view.nbytes)
        return self._inner.readinto(b)

    def readline(self, size: int = -1) -> bytes:
        self.readline_calls += 1
        return self._inner.readline(size)

    def close(self) -> None:
        self._inner.close()

    def __enter__(self) -> _RecordingGzipStream:
        self._inner.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._inner.__exit__(exc_type, exc_val, exc_tb)


def _make_multi_chunk_hash_table(module_obj: object) -> object:
    """Create a HashTable whose serialized table (~16 KiB) spans multiple small chunks."""
    ht = module_obj.HashTable(hashbits=10, depth=4, maxtime=1024)
    ht.store("Track Alpha", [(10, 12), (25, 33), (40, 5), (55, 512)])
    ht.store("Track Beta", [(5, 12), (18, 44), (99, 1020)])
    ht.params["samplerate"] = 11025
    return ht


class TestChunkedGzipStreamingDeserialization:
    """Verify HashTable.load_pkl streams gzip reads in bounded chunks safely."""

    def test_stream_chunk_constant_is_4_mib_across_constants_and_hash_table_modules(
        self,
        bare_hash_table: object,
    ) -> None:
        from src.core.config import constants

        expected = 4 * 1024 * 1024
        assert getattr(constants, "PKLZ_STREAM_READ_CHUNK_BYTES", None) == expected
        assert getattr(pkg_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", None) == expected
        assert getattr(bare_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", None) == expected

    @pytest.mark.parametrize("protocol", [0, 2, 3, 4, 5])
    def test_load_pkl_delegates_bounded_gzip_reads_across_protocols_0_to_5(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        protocol: int,
    ) -> None:
        small_chunk = 512
        source_ht = _make_multi_chunk_hash_table(bare_hash_table)
        payload = pickle.dumps(source_ht, protocol=protocol)
        assert len(payload) > small_chunk * 4
        pklz_path = _write_gzip_bytes(tmp_path / f"chunked_proto_{protocol}.pklz", payload)

        spies: list[_RecordingGzipStream] = []
        real_gzip_open = pkg_hash_table.gzip.open

        def tracking_gzip_open(*args, **kwargs):
            spy = _RecordingGzipStream(real_gzip_open(*args, **kwargs))
            spies.append(spy)
            return spy

        loaded = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        with patch.object(pkg_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", small_chunk):
            with patch.object(pkg_hash_table.gzip, "open", side_effect=tracking_gzip_open):
                loaded.load_pkl(str(pklz_path))

        assert len(spies) == 1
        spy = spies[0]
        assert spy.closed is True

        # Every delegated read/readinto must be bounded to <= small_chunk
        assert all(
            size is not None and 0 <= size <= small_chunk
            for size in spy.read_sizes
        ), f"Unbounded read() sizes detected: {spy.read_sizes}"
        assert all(
            0 <= size <= small_chunk
            for size in spy.readinto_sizes
        ), f"Unbounded readinto() sizes detected: {spy.readinto_sizes}"
        if protocol >= 2:
            assert (len(spy.read_sizes) + len(spy.readinto_sizes)) > 4

        # Deserialized state must match source bit-for-bit
        assert loaded.names == source_ht.names
        assert loaded.params == source_ht.params
        assert loaded.ht_version == source_ht.ht_version
        assert loaded.hashbits == source_ht.hashbits
        assert loaded.depth == source_ht.depth
        assert np.array_equal(loaded.table, source_ht.table)
        assert np.array_equal(loaded.counts, source_ht.counts)
        assert np.array_equal(loaded.hashesperid, source_ht.hashesperid)

    def test_chunked_streaming_preserves_allowlist_rejection_pre_mutation_and_closure(
        self,
        tmp_path: Path,
    ) -> None:
        small_chunk = 256
        bad_global_path = _write_gzip_bytes(
            tmp_path / "chunked_disallowed.pklz",
            _global_reduce_payload("os", "system"),
        )
        empty_shell_path = _write_gzip_bytes(
            tmp_path / "chunked_empty_shell.pklz",
            _empty_hashtable_shell_payload(),
        )

        spies: list[_RecordingGzipStream] = []
        real_gzip_open = pkg_hash_table.gzip.open

        def tracking_gzip_open(*args, **kwargs):
            spy = _RecordingGzipStream(real_gzip_open(*args, **kwargs))
            spies.append(spy)
            return spy

        ht = pkg_hash_table.HashTable(hashbits=5, depth=3, maxtime=128)
        ht.store("Original Track", [(1, 2)])
        ht.params["origin"] = "sentinel"

        for bad_path in (bad_global_path, empty_shell_path):
            with patch.object(pkg_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", small_chunk):
                with patch.object(pkg_hash_table.gzip, "open", side_effect=tracking_gzip_open):
                    with pytest.raises(pickle.UnpicklingError):
                        ht.load_pkl(str(bad_path))

            assert spies[-1].closed is True
            assert ht.hashbits == 5
            assert ht.depth == 3
            assert ht.names == ["Original Track"]
            assert ht.params == {"origin": "sentinel"}
            bad_path.unlink()
            assert not bad_path.exists()

    @pytest.mark.parametrize("corruption_mode", ["truncated", "corrupted_crc"])
    def test_truncated_or_corrupted_gzip_fails_cleanly_without_mutation_and_closes_handle(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        corruption_mode: str,
    ) -> None:
        small_chunk = 512
        source_ht = _make_multi_chunk_hash_table(bare_hash_table)
        valid_path = _write_gzip_bytes(
            tmp_path / f"source_{corruption_mode}.pklz",
            pickle.dumps(source_ht, protocol=4),
        )
        raw_gz = valid_path.read_bytes()

        corrupt_path = tmp_path / f"bad_{corruption_mode}.pklz"
        if corruption_mode == "truncated":
            corrupt_path.write_bytes(raw_gz[: max(12, len(raw_gz) // 2)])
        else:
            # Flip bits in the trailing 8-byte gzip CRC32/ISIZE footer
            tampered = bytearray(raw_gz)
            tampered[-6] ^= 0xFF
            tampered[-5] ^= 0xAA
            corrupt_path.write_bytes(bytes(tampered))

        spies: list[_RecordingGzipStream] = []
        real_gzip_open = pkg_hash_table.gzip.open

        def tracking_gzip_open(*args, **kwargs):
            spy = _RecordingGzipStream(real_gzip_open(*args, **kwargs))
            spies.append(spy)
            return spy

        ht = pkg_hash_table.HashTable(hashbits=5, depth=3, maxtime=128)
        ht.store("Original Track", [(1, 2)])
        ht.params["origin"] = "sentinel"

        with patch.object(pkg_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", small_chunk):
            with patch.object(pkg_hash_table.gzip, "open", side_effect=tracking_gzip_open):
                with pytest.raises((EOFError, OSError, gzip.BadGzipFile, pickle.UnpicklingError)):
                    ht.load_pkl(str(corrupt_path))

        assert len(spies) == 1
        assert spies[0].closed is True
        assert ht.hashbits == 5
        assert ht.depth == 3
        assert ht.names == ["Original Track"]
        assert ht.params == {"origin": "sentinel"}
        corrupt_path.unlink()
        assert not corrupt_path.exists()

    def test_uncompressed_and_caller_file_object_bypass_gzip_wrapping(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        source_ht = _make_multi_chunk_hash_table(bare_hash_table)

        # 1. Uncompressed pickle file (compresslevel=0)
        raw_path = tmp_path / "uncompressed.pklz"
        source_ht.save(str(raw_path), compresslevel=0)

        with patch.object(
            pkg_hash_table.gzip,
            "open",
            side_effect=AssertionError("gzip.open must not be called for uncompressed pickles"),
        ):
            loaded_raw = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
            loaded_raw.load_pkl(str(raw_path))
        assert loaded_raw.names == source_ht.names
        assert np.array_equal(loaded_raw.table, source_ht.table)
        raw_path.unlink()
        assert not raw_path.exists()

        # 2. Caller-supplied falsy file_object stream
        stream = _FalsyBytesStream()
        source_ht.save(str(tmp_path / "unused.pklz"), file_object=stream)
        stream.seek(0)

        with patch.object(
            pkg_hash_table.gzip,
            "open",
            side_effect=AssertionError("gzip.open must not be called for caller file_object"),
        ):
            loaded_stream = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
            loaded_stream.load_pkl(str(tmp_path / "unused.pklz"), file_object=stream)

        assert stream.closed is False
        assert loaded_stream.names == source_ht.names
        assert np.array_equal(loaded_stream.table, source_ht.table)


class TestLoadPklMetadataParityAndSkipping:
    """Verify load_pkl_metadata() parity, table skipping, memory bounds, and oversized frames."""

    @pytest.mark.parametrize("protocol", [0, 2, 3, 4, 5])
    def test_load_pkl_metadata_matches_full_load_across_protocols_0_to_5(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        protocol: int,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        source_ht.params["table"] = "keep"
        source_ht.params["nested"] = {"table": "also-keep"}
        payload = pickle.dumps(source_ht, protocol=protocol)
        pklz_path = _write_gzip_bytes(tmp_path / f"meta_proto_{protocol}.pklz", payload)

        full_ht = pkg_hash_table.HashTable(hashbits=4, depth=2, maxtime=64)
        full_ht.load_pkl(str(pklz_path))

        meta = pkg_hash_table.load_pkl_metadata(str(pklz_path))

        expected_total = int(np.sum(full_ht.counts))
        expected_stored = int(np.sum(np.minimum(full_ht.depth, full_ht.counts)))
        expected_dropped = expected_total - expected_stored

        assert isinstance(meta, pkg_hash_table.HashTableMetadata)
        assert meta.names == full_ht.names
        assert np.array_equal(meta.counts, full_ht.counts)
        assert np.array_equal(meta.hashesperid, full_ht.hashesperid)
        assert meta.hashbits == full_ht.hashbits
        assert meta.depth == full_ht.depth
        assert meta.maxtimebits == full_ht.maxtimebits
        assert meta.ht_version == full_ht.ht_version
        assert meta.params == full_ht.params
        assert meta.params["table"] == "keep"
        assert meta.params["nested"] == {"table": "also-keep"}
        assert meta.total_hashes == expected_total
        assert meta.stored_hashes == expected_stored
        assert meta.dropped_hashes == expected_dropped
        if protocol >= 2:
            assert meta.table_skipped is True

    def test_load_pkl_metadata_supports_uncompressed_pickle(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        source_ht.params["table"] = "keep"
        raw_path = tmp_path / "meta_uncompressed.pklz"
        source_ht.save(str(raw_path), compresslevel=0)

        with patch.object(
            pkg_hash_table.gzip,
            "open",
            side_effect=AssertionError("gzip.open must not be called for uncompressed pickles"),
        ):
            meta = pkg_hash_table.load_pkl_metadata(str(raw_path))

        assert meta.names == source_ht.names
        assert meta.params == source_ht.params
        assert meta.params["table"] == "keep"
        assert meta.hashbits == source_ht.hashbits
        assert meta.depth == source_ht.depth
        assert meta.maxtimebits == source_ht.maxtimebits
        assert meta.ht_version == source_ht.ht_version
        assert np.array_equal(meta.counts, source_ht.counts)
        assert np.array_equal(meta.hashesperid, source_ht.hashesperid)
        assert meta.table_skipped is True
        raw_path.unlink()
        assert not raw_path.exists()

    @pytest.mark.parametrize(
        "target_prefix",
        [NUMPY_CORE_LEGACY_PREFIX, NUMPY_CORE_MODERN_PREFIX],
    )
    def test_load_pkl_metadata_numpy_1x_and_2x_prefixes_emit_zero_deprecation_warnings(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        target_prefix: str,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        raw = pickle.dumps(source_ht, protocol=2)
        legacy_b = NUMPY_CORE_LEGACY_PREFIX.encode("ascii")
        modern_b = NUMPY_CORE_MODERN_PREFIX.encode("ascii")

        if target_prefix == NUMPY_CORE_LEGACY_PREFIX:
            rewritten = raw.replace(modern_b, legacy_b)
        else:
            rewritten = raw.replace(legacy_b, modern_b)

        pklz_path = _write_gzip_bytes(tmp_path / f"meta_numpy_{target_prefix}.pklz", rewritten)

        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always", DeprecationWarning)
            meta = pkg_hash_table.load_pkl_metadata(str(pklz_path))

        numpy_core_warnings = [
            w for w in recorded
            if issubclass(w.category, DeprecationWarning)
            and NUMPY_CORE_LEGACY_PREFIX in str(w.message)
        ]
        assert numpy_core_warnings == []
        assert meta.names == source_ht.names
        assert np.array_equal(meta.counts, source_ht.counts)
        assert meta.table_skipped is True

    @pytest.mark.parametrize(
        "encoded_module",
        ["hash_table", "src.core.fingerprinter.audfprint.hash_table"],
    )
    def test_load_pkl_metadata_supports_dual_import_module_identities(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        encoded_module: str,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        raw = pickle.dumps(source_ht, protocol=2)
        if encoded_module != "hash_table":
            raw = raw.replace(
                b"chash_table\nHashTable\n",
                f"c{encoded_module}\nHashTable\n".encode("ascii"),
            )
            assert encoded_module.encode("ascii") in raw

        pklz_path = _write_gzip_bytes(
            tmp_path / f"meta_dual_{encoded_module.replace('.', '_')}.pklz",
            raw,
        )

        bare_meta = bare_hash_table.load_pkl_metadata(str(pklz_path))
        assert bare_meta.names == source_ht.names
        assert bare_meta.table_skipped is True

        pkg_meta = pkg_hash_table.load_pkl_metadata(str(pklz_path))
        assert pkg_meta.names == source_ht.names
        assert pkg_meta.table_skipped is True

    @pytest.mark.parametrize("protocol", [2, 4, 5])
    def test_load_pkl_metadata_skips_multi_mb_table_within_bounded_peak_memory(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        protocol: int,
    ) -> None:
        # 2**15 * 64 * 4 bytes = 8 MiB table; counts is only 128 KiB.
        ht = bare_hash_table.HashTable(hashbits=15, depth=64, maxtime=1024)
        ht.store("Large Table Track", [(10, 100), (20, 200), (30, 300)])
        ht.params["table"] = "keep"
        assert ht.table.nbytes == 8 * 1024 * 1024

        pklz_path = _write_gzip_bytes(
            tmp_path / f"multi_mb_proto_{protocol}.pklz",
            pickle.dumps(ht, protocol=protocol),
        )
        small_chunk = 256 * 1024

        with patch.object(pkg_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", small_chunk):
            tracemalloc.start()
            try:
                meta = pkg_hash_table.load_pkl_metadata(str(pklz_path))
                _current, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()

        assert meta.table_skipped is True
        assert meta.names == ["Large Table Track"]
        assert meta.params["table"] == "keep"
        assert meta.total_hashes == 3
        # Peak Python allocation must stay well below the 8 MiB table size.
        assert peak < 4 * 1024 * 1024, f"Peak traced memory too high: {peak} bytes"

    @pytest.mark.parametrize("protocol", [4, 5])
    def test_load_pkl_metadata_handles_oversized_pickle_frame_without_full_buffering(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        protocol: int,
    ) -> None:
        small_chunk = 512
        source_ht = _make_multi_chunk_hash_table(bare_hash_table)
        payload = pickle.dumps(source_ht, protocol=protocol)
        assert len(payload) > small_chunk * 4
        pklz_path = _write_gzip_bytes(tmp_path / f"oversized_frame_p{protocol}.pklz", payload)

        spies: list[_RecordingGzipStream] = []
        real_gzip_open = pkg_hash_table.gzip.open

        def tracking_gzip_open(*args, **kwargs):
            spy = _RecordingGzipStream(real_gzip_open(*args, **kwargs))
            spies.append(spy)
            return spy

        with patch.object(pkg_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", small_chunk):
            with patch.object(pkg_hash_table.gzip, "open", side_effect=tracking_gzip_open):
                meta = pkg_hash_table.load_pkl_metadata(str(pklz_path))

        assert len(spies) == 1
        spy = spies[0]
        assert spy.closed is True
        assert all(
            size is not None and 0 <= size <= small_chunk
            for size in spy.read_sizes
        ), f"Unbounded read() sizes detected: {spy.read_sizes}"
        assert all(
            0 <= size <= small_chunk
            for size in spy.readinto_sizes
        ), f"Unbounded readinto() sizes detected: {spy.readinto_sizes}"
        assert meta.table_skipped is True
        assert meta.names == source_ht.names
        assert np.array_equal(meta.counts, source_ht.counts)

    def test_load_pkl_metadata_raises_fallback_when_skipped_table_leaks_via_memo(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        ht = _make_populated_hash_table(bare_hash_table)
        # Alias ht.table inside params so pickle memoization reuses the skipped table object
        ht.params["aliased_table"] = ht.table
        pklz_path = _write_gzip_bytes(
            tmp_path / "memo_leaked_table.pklz",
            pickle.dumps(ht, protocol=5),
        )

        with pytest.raises(pkg_hash_table._MetadataFallbackRequired):
            pkg_hash_table.load_pkl_metadata(str(pklz_path))


class TestLoadPklMetadataSecurityAndLifecycle:
    """Verify load_pkl_metadata() upholds allowlist safety, validation, and handle closure."""

    @pytest.mark.parametrize(
        ("module", "name"),
        [
            ("os", "system"),
            ("posix", "system"),
            ("nt", "system"),
            ("subprocess", "Popen"),
            ("builtins", "eval"),
            ("builtins", "getattr"),
        ],
    )
    def test_disallowed_globals_rejected_without_execution_or_fallback(
        self,
        tmp_path: Path,
        module: str,
        name: str,
    ) -> None:
        payload = _global_reduce_payload(module, name)
        pklz_path = _write_gzip_bytes(tmp_path / f"meta_malicious_{module}_{name}.pklz", payload)

        with patch("os.system", side_effect=AssertionError("os.system executed")):
            with patch("subprocess.Popen", side_effect=AssertionError("Popen executed")):
                with patch.object(
                    pkg_hash_table.HashTable,
                    "load_pkl",
                    side_effect=AssertionError("Must not fall back to HashTable.load_pkl"),
                ):
                    with pytest.raises(pickle.UnpicklingError, match="Disallowed pickle global"):
                        pkg_hash_table.load_pkl_metadata(str(pklz_path))

    def test_uncompressed_disallowed_global_rejected_and_handle_closed(
        self,
        tmp_path: Path,
    ) -> None:
        raw_bad = tmp_path / "meta_crafted_raw.pklz"
        raw_bad.write_bytes(_global_reduce_payload("os", "system"))

        with patch("os.system", side_effect=AssertionError("os.system executed")):
            with pytest.raises(pickle.UnpicklingError, match="Disallowed pickle global"):
                pkg_hash_table.load_pkl_metadata(str(raw_bad))

        raw_bad.unlink()
        assert not raw_bad.exists()

    @pytest.mark.parametrize(
        ("label", "payload"),
        [
            ("reduce", _global_reduce_payload("hash_table", "HashTable", arg="/nonexistent/evil.pklz")),
            ("newobj_args", _newobj_with_args_payload("hash_table", "HashTable", arg="/nonexistent/evil.pklz")),
            ("newobj_ex_kwargs", _newobj_ex_with_kwargs_payload("hash_table", "HashTable")),
            ("reconstructor_str", _reconstructor_hashtable_base_payload("/nonexistent/evil.pklz")),
            ("reconstructor_none", _reconstructor_hashtable_base_payload(None)),
        ],
    )
    def test_constructor_abuse_rejected_without_init_or_fallback(
        self,
        tmp_path: Path,
        label: str,
        payload: bytes,
    ) -> None:
        pklz_path = _write_gzip_bytes(tmp_path / f"meta_abuse_{label}.pklz", payload)

        with patch.object(
            pkg_hash_table.HashTable,
            "__init__",
            side_effect=AssertionError("HashTable.__init__ must not run during unpickling"),
        ):
            with patch.object(
                pkg_hash_table.HashTable,
                "load_pkl",
                side_effect=AssertionError("Must not fall back to HashTable.load_pkl"),
            ):
                with pytest.raises(pickle.UnpicklingError):
                    pkg_hash_table.load_pkl_metadata(str(pklz_path))

    @pytest.mark.parametrize(
        "root_obj",
        [
            {"not": "a hash table"},
            np.zeros((2, 2), dtype=np.uint32),
            ["list", "root"],
        ],
    )
    def test_non_hashtable_root_rejected_without_fallback(
        self,
        tmp_path: Path,
        root_obj: object,
    ) -> None:
        pklz_path = _write_gzip_bytes(
            tmp_path / "meta_non_ht_root.pklz",
            pickle.dumps(root_obj, protocol=4),
        )
        with pytest.raises(pickle.UnpicklingError):
            pkg_hash_table.load_pkl_metadata(str(pklz_path))

    def test_empty_hashtable_shell_rejected(self, tmp_path: Path) -> None:
        pklz_path = _write_gzip_bytes(
            tmp_path / "meta_empty_shell.pklz",
            _empty_hashtable_shell_payload(),
        )
        with pytest.raises(pickle.UnpicklingError):
            pkg_hash_table.load_pkl_metadata(str(pklz_path))

    @pytest.mark.parametrize(
        ("mutated_field", "bad_value"),
        [
            ("hashesperid", None),
            ("table", None),
            ("ht_version", True),
            ("params", "not-a-dict"),
        ],
    )
    def test_incomplete_or_malformed_shell_rejected(
        self,
        tmp_path: Path,
        mutated_field: str,
        bad_value: object,
    ) -> None:
        valid_state = {
            "ht_version": pkg_hash_table.HT_VERSION,
            "params": {"k": "v"},
            "hashbits": 9,
            "depth": 7,
            "maxtimebits": 14,
            "table": np.zeros((1 << 4, 2), dtype=np.uint32),
            "counts": np.zeros(1 << 4, dtype=np.int32),
            "names": ["Partial"],
            "hashesperid": np.zeros(1, dtype=np.uint32),
        }
        if bad_value is None:
            del valid_state[mutated_field]
        else:
            valid_state[mutated_field] = bad_value

        pklz_path = _write_gzip_bytes(
            tmp_path / f"meta_partial_{mutated_field}.pklz",
            _partial_hashtable_shell_payload(valid_state),
        )
        with pytest.raises(pickle.UnpicklingError):
            pkg_hash_table.load_pkl_metadata(str(pklz_path))

    def test_legacy_ht_version_below_compat_threshold_raises_value_error(
        self,
        tmp_path: Path,
    ) -> None:
        legacy_state = {
            "ht_version": pkg_hash_table.HT_OLD_COMPAT_VERSION - 1,
            "params": {},
            "hashbits": 4,
            "depth": 2,
            "maxtimebits": 10,
            "table": np.zeros((1 << 4, 2), dtype=np.uint32),
            "counts": np.zeros(1 << 4, dtype=np.int32),
            "names": ["Old"],
            "hashesperid": np.zeros(1, dtype=np.uint32),
        }
        pklz_path = _write_gzip_bytes(
            tmp_path / "meta_legacy_version.pklz",
            _partial_hashtable_shell_payload(legacy_state),
        )
        with pytest.raises(ValueError, match=str(pkg_hash_table.HT_OLD_COMPAT_VERSION)):
            pkg_hash_table.load_pkl_metadata(str(pklz_path))

    @pytest.mark.parametrize("corruption_mode", ["truncated", "corrupted_crc"])
    def test_truncated_or_corrupted_gzip_fails_cleanly_and_closes_handle(
        self,
        tmp_path: Path,
        bare_hash_table: object,
        corruption_mode: str,
    ) -> None:
        small_chunk = 512
        source_ht = _make_multi_chunk_hash_table(bare_hash_table)
        valid_path = _write_gzip_bytes(
            tmp_path / f"meta_source_{corruption_mode}.pklz",
            pickle.dumps(source_ht, protocol=4),
        )
        raw_gz = valid_path.read_bytes()

        corrupt_path = tmp_path / f"meta_bad_{corruption_mode}.pklz"
        if corruption_mode == "truncated":
            corrupt_path.write_bytes(raw_gz[: max(12, len(raw_gz) // 2)])
        else:
            tampered = bytearray(raw_gz)
            tampered[-6] ^= 0xFF
            tampered[-5] ^= 0xAA
            corrupt_path.write_bytes(bytes(tampered))

        spies: list[_RecordingGzipStream] = []
        real_gzip_open = pkg_hash_table.gzip.open

        def tracking_gzip_open(*args, **kwargs):
            spy = _RecordingGzipStream(real_gzip_open(*args, **kwargs))
            spies.append(spy)
            return spy

        with patch.object(pkg_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", small_chunk):
            with patch.object(pkg_hash_table.gzip, "open", side_effect=tracking_gzip_open):
                with pytest.raises((EOFError, OSError, gzip.BadGzipFile, pickle.UnpicklingError)):
                    pkg_hash_table.load_pkl_metadata(str(corrupt_path))

        assert len(spies) == 1
        assert spies[0].closed is True
        corrupt_path.unlink()
        assert not corrupt_path.exists()

    def test_deterministic_gzip_handle_closure_on_success_and_failure(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        valid_path = _write_gzip_bytes(
            tmp_path / "meta_valid_close.pklz",
            pickle.dumps(source_ht, protocol=4),
        )
        bad_path = _write_gzip_bytes(
            tmp_path / "meta_bad_close.pklz",
            _global_reduce_payload("os", "system"),
        )

        opened_handles: list[gzip.GzipFile] = []
        real_gzip_open = pkg_hash_table.gzip.open

        def tracking_open(*args, **kwargs):
            fh = real_gzip_open(*args, **kwargs)
            opened_handles.append(fh)
            return fh

        with patch.object(pkg_hash_table.gzip, "open", side_effect=tracking_open):
            meta = pkg_hash_table.load_pkl_metadata(str(valid_path))
        assert meta.names == source_ht.names
        assert len(opened_handles) == 1
        assert opened_handles[0].closed is True

        with patch.object(pkg_hash_table.gzip, "open", side_effect=tracking_open):
            with pytest.raises(pickle.UnpicklingError):
                pkg_hash_table.load_pkl_metadata(str(bad_path))
        assert len(opened_handles) == 2
        assert opened_handles[1].closed is True
        bad_path.unlink()
        assert not bad_path.exists()

    def test_caller_supplied_file_object_remains_open_even_when_falsy(
        self,
        tmp_path: Path,
        bare_hash_table: object,
    ) -> None:
        source_ht = _make_populated_hash_table(bare_hash_table)
        stream = _FalsyBytesStream()
        unused_path = str(tmp_path / "meta_unused.pklz")
        source_ht.save(unused_path, file_object=stream)
        stream.seek(0)

        with patch.object(
            pkg_hash_table.gzip,
            "open",
            side_effect=AssertionError("gzip.open must not be called for caller file_object"),
        ):
            meta = pkg_hash_table.load_pkl_metadata(unused_path, file_object=stream)

        assert stream.closed is False
        assert meta.names == source_ht.names
        assert meta.table_skipped is True
        assert np.array_equal(meta.counts, source_ht.counts)



