# Proposal

## Why

Every `.pklz` fingerprint database stores a fixed-size `2^20 x 100` `uint32` `HashTable.table` array (419.4 MB). Currently, `HashTable.load_pkl()` passes `gzip.open()` directly to `_NumpyCoreCompatUnpickler`, causing Python's `gzip.GzipFile` (`DecompressReader.readinto`) to allocate a full 419 MB temporary buffer during decompression—producing an ~853 MB peak per `.pklz` load (~1.1 GB total with the PySide6 desktop app) across Scanner, Catalog, and Builder. Additionally, `HashTable.get_hits()` pre-allocates the worst-case `(nhashes * depth, 4)` `int32` matrix (96–192 MB on 30–60 minute tracks) before resizing, and `Matcher._approx_match_counts()` copies `allids` and `alltimes` into `int64`.

## What Changes

- Wrap `gzip.open()` inside `HashTable.load_pkl()` (`src/core/fingerprinter/audfprint/hash_table.py`) with a chunked streaming reader (4 MiB slices in `readinto`/`read`) to eliminate the 419 MB double-buffering spike across pickle protocols 0–5 while preserving `_NumpyCoreCompatUnpickler` allowlist enforcement and deterministic gzip handle closure.
- Pre-compute the exact hit count in `HashTable.get_hits()` before allocating the `hits` array, and eliminate unnecessary `int64` array copies in `Matcher._approx_match_counts()` (`src/core/fingerprinter/audfprint/audfprint_match.py`).
- Preserve 100% on-disk `.pklz` compatibility and identical acoustic match scoring across Windows, Linux, and macOS.

## Capabilities

### New Capabilities
<!-- None -->

### Modified Capabilities
- `pklz-deserialization-safety`: Chunked gzip streaming in `HashTable.load_pkl()` preserves allowlisted unpickling, protocols 0–5 compatibility, pre-mutation validation, and deterministic handle closure.
- `high-throughput-local-scanning`: Bounded-memory `.pklz` loading without gzip double-buffering and exact-size hit allocation without altering match scores or `O(D)` outer-DB loading.

## Impact

- Vendored matching engine: `src/core/fingerprinter/audfprint/hash_table.py`, `src/core/fingerprinter/audfprint/audfprint_match.py`
- Tests: `tests/unit/test_pklz_safety.py`, `tests/unit/test_local_matcher.py`, `tests/unit/test_vendored_audfprint.py`

## Non-Goals

- Changing the `.pklz` binary or pickle format.
- Optimizing Long Scan PCM buffering or STFT precision (covered by `stream-long-scan-variations-and-compact-stft`).
- Refactoring `.pklz` compilation or merge parallelism (covered by `optimize-pklz-builder-memory-footprint`).
- Skipping `table` allocation for catalog metadata inspection (covered by `lightweight-pklz-catalog-inspection-and-hygiene`).

## Key Risks

- **Pickle protocol 0–5 edge cases with chunked `read()`/`readinto()`**: Mitigate with round-trip deserialization and handle-closure tests across protocols 0, 2, 3, 4, 5 and uncompressed pickles.
- **Integer overflow or skew-index drift when avoiding `int64` copies in `audfprint_match`**: Mitigate by validating `mintime` normalization and verifying exact match score/offset parity against existing unit tests.
