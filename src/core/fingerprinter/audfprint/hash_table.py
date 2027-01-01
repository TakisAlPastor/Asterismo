# coding=utf-8
"""
hash_table.py

Python implementation of the very simple, fixed-array hash table
used for the audfprint fingerprinter.

2014-05-25 Dan Ellis dpwe@ee.columbia.edu
"""
from __future__ import division, print_function

import _codecs
import dataclasses
import gzip
import math
import os
import random
import struct
import sys

import numpy as np

if sys.version_info[0] >= 3:
    # Python 3 specific definitions
    import pickle  # Py3
else:
    # Python 2 specific definitions
    import cPickle as pickle  # Py2

# .pklz files may encode array internals under "numpy.core.*" (NumPy 1.x) or
# "numpy._core.*" (NumPy 2.x). Rewriting to the active runtime's namespace in the
# custom Unpickler keeps cross-version archives readable without DeprecationWarnings.
try:
    from src.core.config.constants import (
        NUMPY_CORE_LEGACY_PREFIX,
        NUMPY_CORE_MODERN_PREFIX,
        PKLZ_DEFAULT_COMPRESSLEVEL,
        PKLZ_STREAM_READ_CHUNK_BYTES,
    )
except ImportError:  # Standalone vendored audfprint subprocess fallback
    NUMPY_CORE_LEGACY_PREFIX = "numpy.core"
    NUMPY_CORE_MODERN_PREFIX = "numpy._core"
    PKLZ_DEFAULT_COMPRESSLEVEL = 2
    PKLZ_STREAM_READ_CHUNK_BYTES = 4 * 1024 * 1024

_HAS_NUMPY_MODERN_CORE = hasattr(np, "_core")


def _rewrite_numpy_core_module(module, prefer_modern=_HAS_NUMPY_MODERN_CORE):
    """Rewrite NumPy internal pickle module paths to match the active NumPy layout."""
    source_prefix, target_prefix = (
        (NUMPY_CORE_LEGACY_PREFIX, NUMPY_CORE_MODERN_PREFIX)
        if prefer_modern
        else (NUMPY_CORE_MODERN_PREFIX, NUMPY_CORE_LEGACY_PREFIX)
    )
    if module == source_prefix or module.startswith(source_prefix + "."):
        return target_prefix + module[len(source_prefix):]
    return module


_HASH_TABLE_ALLOWED_MODULES = frozenset((
    "hash_table",
    "src.core.fingerprinter.audfprint.hash_table",
))

_REQUIRED_HASH_TABLE_ATTRS = (
    "ht_version",
    "params",
    "hashbits",
    "depth",
    "table",
    "counts",
    "names",
    "hashesperid",
)


def _allowed_pickle_globals(prefer_modern=_HAS_NUMPY_MODERN_CORE):
    """Return the immutable allowlist of (module, name) pickle globals for .pklz files."""
    core_prefix = (
        NUMPY_CORE_MODERN_PREFIX if prefer_modern else NUMPY_CORE_LEGACY_PREFIX
    )
    return frozenset({
        ("numpy", "ndarray"),
        ("numpy", "dtype"),
        (f"{core_prefix}.multiarray", "_reconstruct"),
        (f"{core_prefix}.multiarray", "scalar"),
        (f"{core_prefix}.numeric", "_frombuffer"),
        ("copy_reg", "_reconstructor"),
        ("copyreg", "_reconstructor"),
        ("__builtin__", "object"),
        ("builtins", "object"),
        ("_codecs", "encode"),
    })


_ALLOWED_PICKLE_GLOBALS = _allowed_pickle_globals()


class _ChunkedGzipReader(object):
    """Stream adapter that bounds read/readinto calls to avoid gzip double-buffering."""

    def __init__(self, stream, chunk_size=PKLZ_STREAM_READ_CHUNK_BYTES):
        self._stream = stream
        self._chunk_size = chunk_size

    def readinto(self, b):
        """Fill writable buffer *b* in bounded slices from the underlying stream."""
        with memoryview(b) as view, view.cast("B") as byte_view:
            total = len(byte_view)
            if total == 0:
                return 0
            offset = 0
            while offset < total:
                end = min(offset + self._chunk_size, total)
                n = self._stream.readinto(byte_view[offset:end])
                if not n:
                    break
                offset += n
            return offset

    def read(self, size=-1):
        """Read up to *size* bytes (or until EOF) in bounded chunks."""
        if size is not None and 0 <= size <= self._chunk_size:
            return self._stream.read(size)
        chunks = []
        remaining = None if (size is None or size < 0) else size
        while remaining is None or remaining > 0:
            to_read = (
                self._chunk_size
                if remaining is None
                else min(self._chunk_size, remaining)
            )
            chunk = self._stream.read(to_read)
            if not chunk:
                break
            chunks.append(chunk)
            if remaining is not None:
                remaining -= len(chunk)
        return b"".join(chunks)

    def readline(self, size=-1):
        """Delegate line-based reads required by pickle protocol 0."""
        return self._stream.readline(size)


class _NumpyCoreCompatUnpickler(pickle.Unpickler):
    """Restricted unpickler for .pklz archives with NumPy 1.x/2.x compatibility."""

    def find_class(self, module, name):
        if name == "HashTable" and module in _HASH_TABLE_ALLOWED_MODULES:
            return _SafeHashTableStub
        rewritten_module = _rewrite_numpy_core_module(module)
        if (rewritten_module, name) not in _ALLOWED_PICKLE_GLOBALS:
            raise pickle.UnpicklingError(
                f"Disallowed pickle global: {module}.{name}"
            )
        return super().find_class(rewritten_module, name)


if sys.version_info[0] >= 3:
    basestring = (str, bytes)
    pickle_options = {'encoding': 'latin1'}
else:
    basestring = (str, bytes)
    pickle_options = {}


# Current format version
HT_VERSION = 20170724
# Earliest acceptable version
HT_COMPAT_VERSION = 20170724
# Earliest version that can be updated with load_old
HT_OLD_COMPAT_VERSION = 20140920


def _bitsfor(maxval):
    """ Convert a maxval into a number of bits (left shift).
        Raises a ValueError if the maxval is not a power of 2. """
    maxvalbits = int(round(math.log(maxval) / math.log(2)))
    if maxval != (1 << maxvalbits):
        raise ValueError("maxval must be a power of 2, not %d" % maxval)
    return maxvalbits


class HashTable(object):
    """
    Simple hash table for storing and retrieving fingerprint hashes.

    :usage:
       >>> ht = HashTable(size=2**10, depth=100)
       >>> ht.store('identifier', list_of_landmark_time_hash_pairs)
       >>> list_of_ids_tracks = ht.get_hits(hash)
    """

    __module__ = "hash_table"

    def __init__(self, filename=None, hashbits=20, depth=100, maxtime=16384):
        """ allocate an empty hash table of the specified size """
        if filename is not None:
            self.load(filename)
        else:
            self.hashbits = hashbits
            self.depth = depth
            self.maxtimebits = _bitsfor(maxtime)
            # allocate the big table
            size = 2 ** hashbits
            self.table = np.zeros((size, depth), dtype=np.uint32)
            # keep track of number of entries in each list
            self.counts = np.zeros(size, dtype=np.int32)
            # map names to IDs
            self.names = []
            # track number of hashes stored per id
            self.hashesperid = np.zeros(0, np.uint32)
            # Empty params
            self.params = {}
            # Record the current version
            self.ht_version = HT_VERSION
            # Mark as unsaved
            self.dirty = True

    def reset(self):
        """ Reset to empty state (but preserve parameters) """
        self.table[:, :] = 0
        self.counts[:] = 0
        self.names = []
        self.hashesperid.resize(0)
        self.dirty = True

    def store(self, name, timehashpairs):
        """ Store a list of hashes in the hash table
            associated with a particular name (or integer ID) and time.
        """
        id_ = self.name_to_id(name, add_if_missing=True)
        # Now insert the hashes
        hashmask = (1 << self.hashbits) - 1
        # mxtime = self.maxtime
        maxtime = 1 << self.maxtimebits
        timemask = maxtime - 1
        # Try sorting the pairs by hash value, for better locality in storing
        # sortedpairs = sorted(timehashpairs, key=lambda x:x[1])
        sortedpairs = timehashpairs
        # Tried making it an np array to permit vectorization, but slower...
        # sortedpairs = np.array(sorted(timehashpairs, key=lambda x:x[1]),
        #                       dtype=int)
        # Keep only the bottom part of the time value
        # sortedpairs[:,0] = sortedpairs[:,0] % self.maxtime
        # Keep only the bottom part of the hash value
        # sortedpairs[:,1] = sortedpairs[:,1] & hashmask
        # The id value is based on (id_ + 1) to avoid an all-zero value.
        idval = (id_ + 1) << self.maxtimebits
        for time_, hash_ in sortedpairs:
            # Keep only the bottom part of the hash value
            hash_ &= hashmask
            # How many already stored for this hash?
            count = self.counts[hash_]
            # Keep only the bottom part of the time value
            # time_ %= mxtime
            time_ &= timemask
            # Mixin with ID
            val = (idval + time_)  # .astype(np.uint32)
            if count < self.depth:
                # insert new val in next empty slot
                # slot = self.counts[hash_]
                self.table[hash_, count] = val
            else:
                # Choose a point at random
                slot = random.randint(0, count)
                # Only store if random slot wasn't beyond end
                if slot < self.depth:
                    self.table[hash_, slot] = val
            # Update record of number of vals in this bucket
            self.counts[hash_] = count + 1
        # Record how many hashes we (attempted to) save for this id
        self.hashesperid[id_] += len(timehashpairs)
        # Mark as unsaved
        self.dirty = True

    def get_entry(self, hash_):
        """ Return np.array of [id, time] entries
            associate with the given hash as rows.
        """
        vals = self.table[hash_, :min(self.depth, self.counts[hash_])]
        maxtimemask = (1 << self.maxtimebits) - 1
        # ids we report externally start at 0, but in table they start at 1.
        ids = (vals >> self.maxtimebits) - 1
        return np.c_[ids, vals & maxtimemask].astype(np.int32)

    def get_hits(self, hashes):
        """ Return np.array of [id, delta_time, hash, time] rows
            associated with each element in hashes array of [time, hash] rows.
            This version has get_entry() inlined, it's about 30% faster.
        """
        hashes_arr = np.asarray(hashes)
        if hashes_arr.size == 0:
            return np.empty((0, 4), dtype=np.int32)
        maxtimemask = (1 << self.maxtimebits) - 1
        hashmask = (1 << self.hashbits) - 1
        # Pre-compute exact hit count to avoid worst-case (nhashes * depth, 4) allocation.
        masked_hashes = hashes_arr[:, 1] & hashmask
        bucket_counts = np.minimum(self.depth, self.counts[masked_hashes])
        total_hits = int(np.sum(bucket_counts))
        if total_hits == 0:
            return np.empty((0, 4), dtype=np.int32)
        hits = np.empty((total_hits, 4), dtype=np.int32)
        times = hashes_arr[:, 0]
        nhits = 0
        for ix in np.flatnonzero(bucket_counts):
            nids = int(bucket_counts[ix])
            hash_ = masked_hashes[ix]
            time_ = times[ix]
            tabvals = self.table[hash_, :nids]
            end = nhits + nids
            # Make external IDs start from 0.
            hits[nhits:end, 0] = (tabvals >> self.maxtimebits) - 1
            # Cast masked uint32 timestamps to signed int32 before subtracting query time
            # to avoid unsigned underflow under NumPy 2.x (NEP 50).
            hits[nhits:end, 1] = (tabvals & maxtimemask).astype(np.int32) - time_
            hits[nhits:end, 2] = hash_
            hits[nhits:end, 3] = time_
            nhits = end
        return hits

    def save(self, name, params=None, file_object=None, compresslevel=PKLZ_DEFAULT_COMPRESSLEVEL):
        """ Save hash table to file <name>,
            including optional addition params
        """
        # Merge in any provided params
        if params:
            for key in params:
                self.params[key] = params[key]
        if file_object is not None:
            pickle.dump(self, file_object, pickle.HIGHEST_PROTOCOL)
        elif compresslevel == 0:
            with open(name, 'wb') as f:
                pickle.dump(self, f, pickle.HIGHEST_PROTOCOL)
        else:
            with gzip.open(name, 'wb', compresslevel=compresslevel) as f:
                pickle.dump(self, f, pickle.HIGHEST_PROTOCOL)
        self.dirty = False
        nhashes = int(np.sum(self.counts))
        # Report the proportion of dropped hashes (overfull table)
        dropped = nhashes - int(np.sum(np.minimum(self.depth, self.counts)))
        print("Saved fprints for", sum(n is not None for n in self.names),
              "files (", nhashes, "hashes) to", name,
              "(%.2f%% dropped)" % (100.0 * dropped / max(1, nhashes)))

    def load(self, name):
        """ Read either pklz or mat-format hash table file """
        ext = os.path.splitext(name)[1]
        if ext == '.mat':
            self.load_matlab(name)
        else:
            self.load_pkl(name)
        nhashes = int(np.sum(self.counts))
        # Report the proportion of dropped hashes (overfull table)
        dropped = nhashes - int(np.sum(np.minimum(self.depth, self.counts)))
        print("Read fprints for", sum(n is not None for n in self.names),
              "files (", nhashes, "hashes) from", name,
              "(%.2f%% dropped)" % (100.0 * dropped / max(1, nhashes)))

    def load_pkl(self, name, file_object=None):
        """ Read hash table values from pickle file <name>. """
        if file_object is not None:
            temp = _NumpyCoreCompatUnpickler(file_object, **pickle_options).load()
        else:
            with open(name, 'rb') as raw_f:
                magic = raw_f.read(2)
                if magic != b"\x1f\x8b":
                    raw_f.seek(0)
                    temp = _NumpyCoreCompatUnpickler(raw_f, **pickle_options).load()
                else:
                    temp = None
            if magic == b"\x1f\x8b":
                with gzip.open(name, 'rb') as f:
                    chunked = _ChunkedGzipReader(f, PKLZ_STREAM_READ_CHUNK_BYTES)
                    temp = _NumpyCoreCompatUnpickler(chunked, **pickle_options).load()
                    # Trigger gzip EOF trailer (CRC32/ISIZE) verification even when
                    # framed pickle protocols stop at the exact last payload byte.
                    chunked.read(1)
        _validate_unpickled_hash_table(temp)
        if temp.ht_version < HT_OLD_COMPAT_VERSION:
            raise ValueError('Version of ' + name + ' is ' + str(temp.ht_version)
                             + ' which is not at least ' +
                             str(HT_OLD_COMPAT_VERSION))
        # assert temp.ht_version >= HT_COMPAT_VERSION
        params = temp.params
        if hasattr(temp, 'maxtimebits'):
            maxtimebits = temp.maxtimebits
        else:
            maxtimebits = _bitsfor(temp.maxtime)
        self.hashbits = temp.hashbits
        self.depth = temp.depth
        self.maxtimebits = maxtimebits
        if temp.ht_version < HT_COMPAT_VERSION:
            # Need to upgrade the database.
            print("Loading database version", temp.ht_version,
                  "in compatibility mode.")
            # Offset all the nonzero bins with one ID count.
            temp.table += np.array(1 << self.maxtimebits).astype(np.uint32) * (
                temp.table != 0)
            temp.ht_version = HT_VERSION
        self.table = temp.table
        self.ht_version = temp.ht_version
        self.counts = temp.counts
        self.names = temp.names
        self.hashesperid = np.array(temp.hashesperid).astype(np.uint32)
        self.dirty = False
        self.params = params

    def load_matlab(self, name):
        """ Read hash table from version saved by Matlab audfprint.
        :params:
          name : str
            filename of .mat matlab fp dbase file
        :side_effects:
          Sets up attributes of self including
          params : dict
            dictionary of parameters from the Matlab file including
              'mat_version' : float
                version read from Matlab file (must be >= 0.90)
              'hoptime' : float
                hoptime read from Matlab file (must be 0.02322)
              'targetsr' : float
                target sampling rate from Matlab file (must be 11025)
        """
        try:
            import scipy.io
        except ImportError as exc:
            raise RuntimeError(
                "Loading legacy MATLAB .mat hash tables requires optional 'scipy', "
                "which is not bundled in Asterismo."
            ) from exc
        mht = scipy.io.loadmat(name)
        params = {}
        params['mat_version'] = mht['HT_params'][0][0][-1][0][0]
        assert params['mat_version'] >= 0.9
        self.hashbits = _bitsfor(mht['HT_params'][0][0][0][0][0])
        self.depth = mht['HT_params'][0][0][1][0][0]
        self.maxtimebits = _bitsfor(mht['HT_params'][0][0][2][0][0])
        params['hoptime'] = mht['HT_params'][0][0][3][0][0]
        params['targetsr'] = mht['HT_params'][0][0][4][0][0]
        params['nojenkins'] = mht['HT_params'][0][0][5][0][0]
        # Python doesn't support the (pointless?) jenkins hashing
        assert params['nojenkins']
        self.table = mht['HashTable'].T
        self.counts = mht['HashTableCounts'][0]
        self.names = [str(val[0]) if len(val) > 0 else []
                      for val in mht['HashTableNames'][0]]
        self.hashesperid = np.array(
            mht['HashTableLengths'][0]).astype(np.uint32)
        # Matlab uses 1-origin for the IDs in the hashes, but the Python code
        # also skips using id_ 0, so that names[0] corresponds to id_ 1.
        # Otherwise unmodified database
        self.dirty = False
        self.params = params

    def totalhashes(self):
        """ Return the total count of hashes stored in the table """
        return np.sum(self.counts)

    def merge(self, ht):
        """ Merge in the results from another hash table """
        # All the items go into our table, offset by our current size
        # Check compatibility
        assert self.maxtimebits == ht.maxtimebits
        ncurrent = len(self.names)
        # size = len(self.counts)
        self.names += ht.names
        self.hashesperid = np.append(self.hashesperid, ht.hashesperid)
        # Shift all the IDs in the second table down by ncurrent
        idoffset = (1 << self.maxtimebits) * ncurrent
        for hash_ in np.nonzero(ht.counts)[0]:
            allvals = np.r_[self.table[hash_, :self.counts[hash_]],
                            ht.table[hash_, :ht.counts[hash_]] + idoffset]
            # ht.counts[hash_] may be more than the actual number of
            # hashes we obtained, if ht.counts[hash_] > ht.depth.
            # Subselect based on actual size.
            if len(allvals) > self.depth:
                # Our hash bin is filled: randomly subselect the
                # hashes, and update count to accurately track the
                # total number of hashes we've seen for this bin.
                somevals = np.random.permutation(allvals)[:self.depth]
                self.table[hash_,] = somevals
                self.counts[hash_] += ht.counts[hash_]
            else:
                # Our bin isn't full.  Store all the hashes, and
                # accurately track how many values it contains.  This
                # may mean some of the hashes counted for full buckets
                # in ht are "forgotten" if ht.depth < self.depth.
                self.table[hash_, :len(allvals)] = allvals
                self.counts[hash_] = len(allvals)

        self.dirty = True

    def name_to_id(self, name, add_if_missing=False):
        """ Lookup name in the names list, or optionally add. """
        if isinstance(name, basestring):
            # lookup name or assign new
            if name not in self.names:
                if not add_if_missing:
                    raise ValueError("name " + name + " not found")
                # Use an empty slot in the list if one exists.
                try:
                    id_ = self.names.index(None)
                    self.names[id_] = name
                    self.hashesperid[id_] = 0
                except ValueError:
                    self.names.append(name)
                    self.hashesperid = np.append(self.hashesperid, [0])
            id_ = self.names.index(name)
        else:
            # we were passed in a numerical id
            id_ = name
        return id_

    def remove(self, name):
        """ Remove all data for named entity from the hash table. """
        id_ = self.name_to_id(name)
        # Top nybbles of table entries are id_ + 1 (to avoid all-zero entries)
        id_in_table = (self.table >> self.maxtimebits) == id_ + 1
        hashes_removed = 0
        for hash_ in np.nonzero(np.max(id_in_table, axis=1))[0]:
            vals = self.table[hash_, :self.counts[hash_]]
            vals = [v for v, x in zip(vals, id_in_table[hash_])
                    if not x]
            self.table[hash_] = np.hstack([vals,
                                           np.zeros(self.depth - len(vals))])
            # This will forget how many extra hashes we had dropped until now.
            self.counts[hash_] = len(vals)
            hashes_removed += np.sum(id_in_table[hash_])
        self.names[id_] = None
        self.hashesperid[id_] = 0
        self.dirty = True
        print("Removed", name, "(", hashes_removed, "hashes).")

    def retrieve(self, name):
        """Return an np.array of (time, hash) pairs found in the table."""
        id_ = self.name_to_id(name)
        maxtimemask = (1 << self.maxtimebits) - 1
        num_hashes_per_hash = np.sum(
            (self.table >> self.maxtimebits) == (id_ + 1), axis=1)
        hashes_containing_id = np.nonzero(num_hashes_per_hash)[0]
        timehashpairs = np.zeros((int(np.sum(num_hashes_per_hash)), 2), dtype=np.int32)
        hashes_so_far = 0
        for hash_ in hashes_containing_id:
            entries = self.table[hash_, :self.counts[hash_]]
            matching_entries = np.nonzero(
                (entries >> self.maxtimebits) == (id_ + 1))[0]
            times = (entries[matching_entries] & maxtimemask)
            timehashpairs[hashes_so_far: hashes_so_far + len(times), 0] = times
            timehashpairs[hashes_so_far: hashes_so_far + len(times), 1] = hash_
            hashes_so_far += len(times)
        return timehashpairs

    def list(self, print_fn=None):
        """ List all the known items. """
        if not print_fn:
            print_fn = print
        for name, count in zip(self.names, self.hashesperid):
            if name:
                print_fn(name + " (" + str(count) + " hashes)")


class _SafeHashTableStub(HashTable):
    """Unpickling stub that allocates bare HashTable shells without running __init__."""

    def __new__(cls, *args, **kwargs):
        if args or kwargs:
            raise pickle.UnpicklingError(
                "HashTable unpickling does not permit constructor arguments"
            )
        return object.__new__(HashTable)

    def __init__(self, *args, **kwargs):
        raise pickle.UnpicklingError(
            "HashTable.__init__ cannot be invoked during unpickling"
        )


def _validate_unpickled_hash_table(temp, allow_skipped_table=False):
    """Validate an unpickled HashTable object before mutating target state."""
    if not isinstance(temp, HashTable):
        raise pickle.UnpicklingError(
            f"Expected HashTable root object, got {type(temp).__name__}"
        )
    missing = [attr for attr in _REQUIRED_HASH_TABLE_ATTRS if not hasattr(temp, attr)]
    if missing:
        raise pickle.UnpicklingError(
            f"Incomplete HashTable payload; missing attributes: {', '.join(missing)}"
        )
    if allow_skipped_table:
        if not isinstance(temp.table, (np.ndarray, _SkippedTableArray)):
            raise pickle.UnpicklingError(
                f"Invalid HashTable table type: {type(temp.table).__name__}"
            )
    else:
        if isinstance(temp.table, (_SkippedTableArray, _SkippedTableBuffer)):
            raise pickle.UnpicklingError(
                "Skipped table sentinel is not valid for full HashTable load"
            )
    if not (hasattr(temp, "maxtimebits") or hasattr(temp, "maxtime")):
        raise pickle.UnpicklingError(
            "Incomplete HashTable payload; missing 'maxtimebits' or 'maxtime'"
        )
    if isinstance(temp.ht_version, bool) or not isinstance(temp.ht_version, int):
        raise pickle.UnpicklingError(
            f"Invalid HashTable ht_version type: {type(temp.ht_version).__name__}"
        )
    if not isinstance(temp.params, dict):
        raise pickle.UnpicklingError(
            f"Invalid HashTable params type: {type(temp.params).__name__}"
        )


@dataclasses.dataclass(frozen=True)
class HashTableMetadata:
    """Lightweight metadata extracted from a .pklz archive without allocating table."""

    names: list
    counts: np.ndarray
    hashesperid: np.ndarray
    hashbits: int
    depth: int
    maxtimebits: int
    ht_version: int
    params: dict
    total_hashes: int
    stored_hashes: int
    dropped_hashes: int
    table_skipped: bool = False


class _SkippedTableBuffer(object):
    """Sentinel representing raw bytes skipped while streaming HashTable.table."""

    __slots__ = ("nbytes",)

    def __init__(self, nbytes):
        self.nbytes = nbytes


class _SkippedTableArray(object):
    """Sentinel representing a skipped HashTable.table ndarray without allocating it."""

    __slots__ = ("shape", "dtype", "nbytes")

    def __init__(self, shape, dtype, nbytes):
        self.shape = shape
        self.dtype = dtype
        self.nbytes = nbytes


class _MetadataFallbackRequired(Exception):
    """Internal signal that a valid archive layout requires allowlisted full loading."""


def _metadata_frombuffer(buf, dtype, shape, order):
    """Intercept NumPy protocol-5 _frombuffer calls for skipped table buffers."""
    if isinstance(buf, _SkippedTableBuffer):
        return _SkippedTableArray(shape=shape, dtype=dtype, nbytes=buf.nbytes)
    real_frombuffer = (
        np._core.numeric._frombuffer
        if _HAS_NUMPY_MODERN_CORE
        else np.core.numeric._frombuffer
    )
    return real_frombuffer(buf, dtype, shape, order)


def _metadata_codecs_encode(obj, encoding="utf-8", errors="strict"):
    """Pass skipped table buffers through protocol-2 _codecs.encode unchanged."""
    if isinstance(obj, _SkippedTableBuffer):
        return obj
    return _codecs.encode(obj, encoding, errors)


class _MetadataOnlyUnpickler(pickle._Unpickler):
    """Allowlist-enforced streaming unpickler that skips allocating HashTable.table."""

    dispatch = pickle._Unpickler.dispatch.copy()

    def find_class(self, module, name):
        if name == "HashTable" and module in _HASH_TABLE_ALLOWED_MODULES:
            return _SafeHashTableStub
        rewritten_module = _rewrite_numpy_core_module(module)
        if (rewritten_module, name) not in _ALLOWED_PICKLE_GLOBALS:
            raise pickle.UnpicklingError(
                f"Disallowed pickle global: {module}.{name}"
            )
        if name == "_frombuffer" and rewritten_module.endswith(".numeric"):
            return _metadata_frombuffer
        if rewritten_module == "_codecs" and name == "encode":
            return _metadata_codecs_encode
        return super().find_class(rewritten_module, name)

    @staticmethod
    def _is_ndarray_setstate_prefix(items):
        return (
            len(items) == 4
            and isinstance(items[0], int)
            and not isinstance(items[0], bool)
            and isinstance(items[1], tuple)
            and isinstance(items[2], np.dtype)
            and isinstance(items[3], bool)
        )

    def _is_reading_table_buffer(self):
        """Return True only when the next payload opcode is the root HashTable.table buffer."""
        if len(self.metastack) < 2:
            return False
        root_frame = self.metastack[0]
        if not (
            len(root_frame) == 2
            and isinstance(root_frame[0], HashTable)
            and isinstance(root_frame[1], dict)
        ):
            return False
        dict_items = self.metastack[1]
        if (
            len(dict_items) < 2
            or (len(dict_items) % 2 != 0)
            or dict_items[-2] != "table"
        ):
            return False
        target = dict_items[-1]
        if target is _metadata_frombuffer:
            return len(self.metastack) == 2 and len(self.stack) == 0
        if isinstance(target, np.ndarray):
            if len(self.metastack) == 2:
                if self._is_ndarray_setstate_prefix(self.stack):
                    return True
                if (
                    len(self.stack) == 5
                    and self.stack[4] is _metadata_codecs_encode
                    and self._is_ndarray_setstate_prefix(self.stack[:4])
                ):
                    return True
            elif len(self.metastack) == 3 and len(self.stack) == 0:
                inner = self.metastack[2]
                if (
                    len(inner) == 5
                    and inner[4] is _metadata_codecs_encode
                    and self._is_ndarray_setstate_prefix(inner[:4])
                ):
                    return True
        return False

    def _drain_skipped_bytes(self, n):
        """Discard *n* payload bytes in bounded chunks and push a skipped-buffer sentinel."""
        if n > sys.maxsize:
            raise pickle.UnpicklingError(
                f"Skipped payload exceeds system's maximum size of {sys.maxsize} bytes"
            )
        remaining = n
        chunk_size = PKLZ_STREAM_READ_CHUNK_BYTES
        while remaining > 0:
            chunk = self.read(min(remaining, chunk_size))
            if not chunk:
                raise EOFError
            remaining -= len(chunk)
        self.append(_SkippedTableBuffer(nbytes=n))

    def load_frame(self):
        frame_size, = struct.unpack("<Q", self.read(8))
        if frame_size > sys.maxsize:
            raise ValueError("frame size > sys.maxsize: %d" % frame_size)
        if frame_size > PKLZ_STREAM_READ_CHUNK_BYTES:
            # PEP 3154 FRAME is a read-ahead hint; skip full-frame buffering for oversized
            # frames so large table payloads stream without allocating the whole frame.
            if self._unframer.current_frame and self._unframer.current_frame.read() != b"":
                raise pickle.UnpicklingError(
                    "beginning of a new frame before end of current frame"
                )
            self._unframer.current_frame = None
            return
        self._unframer.load_frame(frame_size)

    dispatch[pickle.FRAME[0]] = load_frame

    def load_bytearray8(self):
        n, = struct.unpack("<Q", self.read(8))
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        if n > sys.maxsize:
            raise pickle.UnpicklingError(
                "BYTEARRAY8 exceeds system's maximum size of %d bytes" % sys.maxsize
            )
        b = bytearray(n)
        self.readinto(b)
        self.append(b)

    dispatch[pickle.BYTEARRAY8[0]] = load_bytearray8

    def load_binbytes8(self):
        n, = struct.unpack("<Q", self.read(8))
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        if n > sys.maxsize:
            raise pickle.UnpicklingError(
                "BINBYTES8 exceeds system's maximum size of %d bytes" % sys.maxsize
            )
        self.append(self.read(n))

    dispatch[pickle.BINBYTES8[0]] = load_binbytes8

    def load_binbytes(self):
        n, = struct.unpack("<I", self.read(4))
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        if n > sys.maxsize:
            raise pickle.UnpicklingError(
                "BINBYTES exceeds system's maximum size of %d bytes" % sys.maxsize
            )
        self.append(self.read(n))

    dispatch[pickle.BINBYTES[0]] = load_binbytes

    def load_short_binbytes(self):
        n = self.read(1)[0]
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        self.append(self.read(n))

    dispatch[pickle.SHORT_BINBYTES[0]] = load_short_binbytes

    def load_binunicode(self):
        n, = struct.unpack("<I", self.read(4))
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        if n > sys.maxsize:
            raise pickle.UnpicklingError(
                "BINUNICODE exceeds system's maximum size of %d bytes" % sys.maxsize
            )
        self.append(str(self.read(n), "utf-8", "surrogatepass"))

    dispatch[pickle.BINUNICODE[0]] = load_binunicode

    def load_binunicode8(self):
        n, = struct.unpack("<Q", self.read(8))
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        if n > sys.maxsize:
            raise pickle.UnpicklingError(
                "BINUNICODE8 exceeds system's maximum size of %d bytes" % sys.maxsize
            )
        self.append(str(self.read(n), "utf-8", "surrogatepass"))

    dispatch[pickle.BINUNICODE8[0]] = load_binunicode8

    def load_binstring(self):
        n, = struct.unpack("<i", self.read(4))
        if n < 0:
            raise pickle.UnpicklingError("BINSTRING pickle has negative byte count")
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        self.append(self._decode_string(self.read(n)))

    dispatch[pickle.BINSTRING[0]] = load_binstring

    def load_short_binstring(self):
        n = self.read(1)[0]
        if self._is_reading_table_buffer():
            self._drain_skipped_bytes(n)
            return
        self.append(self._decode_string(self.read(n)))

    dispatch[pickle.SHORT_BINSTRING[0]] = load_short_binstring

    def load_build(self):
        if len(self.stack) >= 2:
            state = self.stack[-1]
            inst = self.stack[-2]
            if (
                isinstance(inst, np.ndarray)
                and isinstance(state, tuple)
                and len(state) == 5
                and isinstance(state[4], _SkippedTableBuffer)
            ):
                self.stack.pop()
                self.stack[-1] = _SkippedTableArray(
                    shape=state[1],
                    dtype=state[2],
                    nbytes=state[4].nbytes,
                )
                return
        pickle._Unpickler.load_build(self)

    dispatch[pickle.BUILD[0]] = load_build


def _contains_skipped_sentinel(value, _seen=None):
    """Return True if *value* or any nested container holds a skipped-table sentinel."""
    if isinstance(value, (_SkippedTableBuffer, _SkippedTableArray)):
        return True
    if isinstance(value, (int, float, bool, str, bytes, bytearray, np.ndarray)) or value is None:
        return False
    if _seen is None:
        _seen = set()
    obj_id = id(value)
    if obj_id in _seen:
        return False
    _seen.add(obj_id)
    if isinstance(value, dict):
        return any(
            _contains_skipped_sentinel(k, _seen) or _contains_skipped_sentinel(v, _seen)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_skipped_sentinel(item, _seen) for item in value)
    if hasattr(value, "__dict__"):
        return _contains_skipped_sentinel(value.__dict__, _seen)
    return False


def load_pkl_metadata(name, file_object=None):
    """Read HashTable metadata from a .pklz or uncompressed pickle without allocating table."""
    if file_object is not None:
        temp = _MetadataOnlyUnpickler(file_object, **pickle_options).load()
    else:
        with open(name, "rb") as raw_f:
            magic = raw_f.read(2)
            if magic != b"\x1f\x8b":
                raw_f.seek(0)
                temp = _MetadataOnlyUnpickler(raw_f, **pickle_options).load()
            else:
                temp = None
        if magic == b"\x1f\x8b":
            with gzip.open(name, "rb") as f:
                chunked = _ChunkedGzipReader(f, PKLZ_STREAM_READ_CHUNK_BYTES)
                temp = _MetadataOnlyUnpickler(chunked, **pickle_options).load()
                # Trigger gzip EOF trailer (CRC32/ISIZE) verification even when
                # framed pickle protocols stop at the exact last payload byte.
                chunked.read(1)

    _validate_unpickled_hash_table(temp, allow_skipped_table=True)

    for attr_name, attr_val in temp.__dict__.items():
        if attr_name != "table" and _contains_skipped_sentinel(attr_val):
            raise _MetadataFallbackRequired(
                f"Skipped table sentinel leaked into metadata attribute '{attr_name}'"
            )

    if temp.ht_version < HT_OLD_COMPAT_VERSION:
        raise ValueError(
            "Version of " + name + " is " + str(temp.ht_version)
            + " which is not at least " + str(HT_OLD_COMPAT_VERSION)
        )

    if hasattr(temp, "maxtimebits"):
        maxtimebits = temp.maxtimebits
    else:
        maxtimebits = _bitsfor(temp.maxtime)

    ht_version = HT_VERSION if temp.ht_version < HT_COMPAT_VERSION else temp.ht_version
    counts = temp.counts
    depth = temp.depth
    total_hashes = int(np.sum(counts))
    stored_hashes = int(np.sum(np.minimum(depth, counts)))
    dropped_hashes = total_hashes - stored_hashes

    return HashTableMetadata(
        names=temp.names,
        counts=counts,
        hashesperid=np.array(temp.hashesperid).astype(np.uint32),
        hashbits=temp.hashbits,
        depth=depth,
        maxtimebits=maxtimebits,
        ht_version=ht_version,
        params=temp.params,
        total_hashes=total_hashes,
        stored_hashes=stored_hashes,
        dropped_hashes=dropped_hashes,
        table_skipped=isinstance(temp.table, _SkippedTableArray),
    )
