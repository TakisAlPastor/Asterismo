# Spec Delta

## ADDED Requirements

### Requirement: Bounded-Memory Local Matching Allocations
Local acoustic matching against a `.pklz` hash table SHALL allocate hit matrices to the exact pre-computed hit count rather than worst-case bucket capacity and SHALL evaluate approximate time-skew alignment counts without allocating full-length `int64` copies of hit IDs or skew times, preserving identical match scores, time offsets, rank ordering, and `O(D)` outer-database loading across Windows, Linux, and macOS.

#### Scenario: Exact-size hit allocation matches worst-case pre-allocation bit-for-bit
- **GIVEN** a populated `HashTable` containing empty, partially filled, and full (at-depth or overfull) hash buckets and a query sequence of `(time, hash)` pairs (including unseen hashes, unmasked hashes above `2^hashbits`, and pairs yielding negative delta times)
- **WHEN** `HashTable.get_hits()` resolves hits for the query
- **THEN** the returned `int32` matrix SHALL be allocated directly to the exact `(total_hits, 4)` shape without pre-allocating `(nhashes * depth, 4)` memory or calling `.resize()`, and its shape, `int32` dtype, row order, and values SHALL match the reference implementation identically.

#### Scenario: Empty query or zero-hit query returns an empty hit matrix without error
- **GIVEN** a populated `HashTable` and either an empty query hash sequence (`0` hashes, as list or NumPy array) or a non-empty query whose hashes have zero stored entries in the table
- **WHEN** `HashTable.get_hits()` and `Matcher.match_hashes()` execute
- **THEN** `get_hits()` SHALL return an empty `(0, 4)` `int32` array with zero wasted capacity and `match_hashes()` SHALL return an empty `(0, 7)` `int32` result array without raising index or reduction errors.

#### Scenario: Approximate match counting avoids full-array int64 copies while preserving exact parity
- **GIVEN** a `Matcher` configured in approximate mode (`exact_count=False`) querying a `HashTable` with tracks producing positive, zero, and negative time skews (covering `find_time_range=False`, `find_time_range=True`, multiple alignments per track, and `hashesfor=0`)
- **WHEN** `Matcher.match_hashes()` executes on Windows, Linux, or macOS
- **THEN** approximate alignment counting SHALL operate on zero-copy `int32` views of hit IDs and skew times without allocating full-length `int64` copies, SHALL NOT mutate the input `hits` matrix in place, and SHALL produce identical track IDs, aligned hash counts, modal time skews, raw counts, time ranges, and unique match hashes as the reference implementation without `int32` overflow.

#### Scenario: Outer-database batch matching combines bounded gzip loading and exact-size matching
- **GIVEN** a batch of candidate tracks matched against one or more `.pklz` databases via `LocalMatcherService`
- **WHEN** local scanning loads each database at most once (`O(D)`) and evaluates candidate query hashes
- **THEN** `.pklz` decompression SHALL stream in bounded chunks, hit evaluation SHALL use exact-size allocation without full-column `int64` copies, and persisted `ScanMatchRecord` scores, time offsets, dominance filtering, and early-stop semantics SHALL remain unchanged across Windows, Linux, and macOS.
