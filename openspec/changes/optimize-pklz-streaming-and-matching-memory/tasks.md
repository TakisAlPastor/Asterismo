# Tasks

## 1. Chunked Gzip Streaming in `HashTable.load_pkl()`

- [x] 1.1 Add failing TDD unit tests in `tests/unit/test_pklz_safety.py` verifying that `HashTable.load_pkl()` delegates bounded-size reads (`<= PKLZ_STREAM_READ_CHUNK_BYTES`, exercised with a small patched chunk size) across pickle protocols 0, 2, 3, 4, and 5, preserves allowlist rejection, pre-mutation safety, deterministic gzip handle closure on truncated/corrupted archives, and leaves uncompressed pickles and caller-supplied `file_object` semantics intact; verify the new bounded-read tests fail before implementation via `.venv/bin/pytest tests/unit/test_pklz_safety.py`.
- [x] 1.2 Add `PKLZ_STREAM_READ_CHUNK_BYTES = 4 * 1024 * 1024` to `src/core/config/constants.py`, import it with standalone `ImportError` fallback in `src/core/fingerprinter/audfprint/hash_table.py`, implement `_ChunkedGzipReader` (`readinto`, `read`, `readline`), and wrap `gzip.open()` inside `HashTable.load_pkl()` while keeping `_NumpyCoreCompatUnpickler` intact; verify all tests pass via `.venv/bin/pytest tests/unit/test_pklz_safety.py`.

## 2. Exact-Size Hit Allocation in `HashTable.get_hits()`

- [x] 2.1 Add failing TDD unit tests in `tests/unit/test_vendored_audfprint.py` verifying that `HashTable.get_hits()` allocates the exact `(total_hits, 4)` `int32` array without worst-case `(nhashes * depth, 4)` pre-allocation or `.resize()`, handles empty lists/arrays, zero-hit queries, overfull buckets (`counts > depth`), unmasked hashes (`>= 2^hashbits`), and negative delta times (NumPy 2.x signed subtraction), and matches reference hit output bit-for-bit; verify the allocation-bound test fails before implementation via `.venv/bin/pytest tests/unit/test_vendored_audfprint.py`.
- [x] 2.2 Refactor `HashTable.get_hits()` in `src/core/fingerprinter/audfprint/hash_table.py` to pre-compute exact `total_hits` via vectorized bucket count lookup, allocate `np.empty((total_hits, 4), dtype=np.int32)` once, skip zero-count buckets, and fill contiguous slices safely without unsigned underflow; verify all tests pass via `.venv/bin/pytest tests/unit/test_vendored_audfprint.py`.

## 3. Zero-Copy Approximate Match Counting in `Matcher._approx_match_counts()`

- [ ] 3.1 Add failing TDD unit tests in `tests/unit/test_vendored_audfprint.py` (and parity assertions in `tests/unit/test_local_matcher.py`) verifying that `Matcher._approx_match_counts()` avoids full-length `int64` copies of `allids`/`alltimes`, skips full `hits` sorting when `find_time_range=False`, does not mutate `hits` in place, handles wide/negative skew ranges without `int32` overflow, and produces identical results for `find_time_range=False`, `find_time_range=True`, multiple alignments per ID, empty hits, and `match_hashes(..., hashesfor=0)`; verify the copy-avoidance test fails before implementation via `.venv/bin/pytest tests/unit/test_vendored_audfprint.py tests/unit/test_local_matcher.py`.
- [ ] 3.2 Update `Matcher._approx_match_counts()` in `src/core/fingerprinter/audfprint/audfprint_match.py` to use zero-copy `int32` views (`allids`, `alltimes`), conditionally sort `hits` only when `self.find_time_range` is `True`, and normalize skew times per candidate ID on the sliced subset without mutating `hits`; verify all tests pass via `.venv/bin/pytest tests/unit/test_vendored_audfprint.py tests/unit/test_local_matcher.py`.

## 4. Cross-Module Integration & Regression Verification

- [ ] 4.1 Add an end-to-end local scanning integration check in `tests/unit/test_local_matcher.py` exercising real gzip-compressed `.pklz` loading through `LocalMatcherService.batch_match()` (verifying `O(D)` outer-DB loading, bounded gzip reads, exact hit matching, and unchanged `ScanMatchRecord` scores/offsets/dominance/early-stop); verify via `.venv/bin/pytest tests/unit/test_local_matcher.py`.
- [ ] 4.2 Run the full unit test suite (`.venv/bin/pytest`) and verify zero regressions across all suites, including `AUDFPRINT_INTEGRITY_MARKERS`, `test_pklz_safety.py`, `test_vendored_audfprint.py`, `test_local_matcher.py`, `test_fingerprint_builder.py`, and `test_catalog_service.py`.

## Workflow follow-up

- Archive the change after implementation and review requirements are satisfied.
- Verify the archived specs against `openspec/specs/`.
