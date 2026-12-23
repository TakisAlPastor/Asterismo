# Proposal

## Why

Compiling `.pklz` fingerprint databases in Harvester/Builder can consume 1.3–1.9 GB of RAM. Multi-part subprocess builds (`parts > 1`, up to 4 workers) spawn up to 4 concurrent `audfprint new` processes, each allocating a full 424 MB `HashTable` (~1.7 GB combined plus ~1.7 GB of uncompressed temporary pickles on disk). Then `audfprint newmerge` (`src/core/fingerprinter/audfprint/audfprint.py`) fails to `del hash_tab2` before loading the next part, keeping 3 full tables (~1.27 GB) live simultaneously. In small batches, `build_batch_inprocess()` allocates its 424 MB `HashTable` before launching the 4-thread extraction pool, overlapping table memory with parallel STFT peaks.

## What Changes

- Explicitly release `hash_tab2` at the end of each merge iteration in `audfprint.py` (`do_cmd` `merge`/`newmerge`) so at most two tables exist during merge.
- Defer `HashTable` allocation in `FingerprintBuilderService.build_batch_inprocess()` (`src/core/fingerprinter/builder.py`) until after parallel hash extraction completes, release intermediate hash arrays once stored (and skip allocation if all tracks fail), and drop `in_memory_ht` in `build_batches()` immediately after inspection.
- Re-architect multi-worker `.pklz` compilation in `FingerprintBuilderService._build_batch_subprocess_with_stats()` and `audfprint.py` to bound concurrent `HashTable` instances to one: parallel `extract` workers write compact, non-pickle binary hash bundles (`.afhb`) with zero worker `HashTable` allocations, then a single `assemble` worker streams them into one `HashTable` in exact deterministic input order while preserving cooperative cancellation, basename sanitization, fast gzip level 2, frozen worker parity, and zero post-write reloads.

## Capabilities

### New Capabilities
<!-- None -->

### Modified Capabilities
- `fast-pklz-compilation-and-indexing`: Bounded-memory multi-worker `.pklz` compilation (`extract` + single-table `assemble`), deferred in-process `HashTable` allocation, and deterministic `merge`/`newmerge` memory release without regressing throughput.
- `pklz-build-integrity-and-parity`: Preserve zero-hash rejection (without allocating `HashTable` when all tracks fail), atomic `.pklz.tmp` writes, deterministic input ordering, cross-platform filename sanitization, and bounds-checked non-pickle hash bundles.
- `pyinstaller-frozen-runtime`: Frozen `--audfprint-worker` command and environment parity for multi-part `extract` and `assemble` subprocesses alongside single-part `new`, `newmerge`, and doctor probes.

## Impact

- Fingerprinter builder, CLI, and constants: `src/core/fingerprinter/builder.py`, `src/core/fingerprinter/audfprint/audfprint.py`, `src/core/config/constants.py`
- Tests: `tests/unit/test_fingerprint_builder.py`, `tests/unit/test_vendored_audfprint.py`, `tests/integration/test_pklz_pipeline.py`

## Non-Goals

- Changing `.pklz` file format or matching behavior (already completed in `optimize-pklz-streaming-and-matching-memory` and `stream-long-scan-variations-and-compact-stft`).
- Altering audio splitting logic (`AudioSplitterService`).
- Changing catalog metadata inspection (covered by pending change `lightweight-pklz-catalog-inspection-and-hygiene`).

## Key Risks

- **Spec evolution for multi-part builds**: Existing `fast-pklz-compilation-and-indexing` and `pyinstaller-frozen-runtime` scenarios expect multi-part pickle intermediates and `newmerge`; update delta specs explicitly and verify Windows, Linux, and macOS frozen worker parity.
- **Compilation throughput regression**: Empirical profiling confirmed 4 Python threads yield 0.94x on GIL-bound landmark extraction; keeping multi-process `extract` workers (with 0 `HashTable`s) preserves multi-core CPU throughput while serializing only fast streaming `ht.store()` assembly.
