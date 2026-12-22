"""同一工作区的公开法条来源快照，保存已核原文和版本时效。"""

import json
import sqlite3
from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import time


STATUTE_CACHE_TTL = 24 * 60 * 60
MAX_ENTRIES = 512
MAX_SNAPSHOT_BYTES = 256 * 1024


class StatuteSourceCache:
    def __init__(self, path=None, *, legacy_path=None, refresh=False, clock=time):
        self.path = Path(path) if path is not None else None
        legacy = Path(legacy_path) if legacy_path is not None else None
        self.legacy_path = legacy if legacy != self.path else None
        self.refresh = refresh
        self.clock = clock
        self.memory = OrderedDict()
        self.invalidated_families = set()
        self.lock = Lock()

    @staticmethod
    def _connect(path, *, initialize=False):
        if path.is_symlink() or path.parent.is_symlink():
            raise OSError("invalid statute cache path")
        connection = sqlite3.connect(path, timeout=1)
        try:
            if initialize:
                connection.execute("CREATE TABLE IF NOT EXISTS source_snapshots ("
                                   "cache_key TEXT PRIMARY KEY, fetched_at REAL NOT NULL, payload TEXT NOT NULL, "
                                   "payload_hash TEXT NOT NULL)")
                connection.execute("CREATE TABLE IF NOT EXISTS source_families ("
                                   "cache_key TEXT PRIMARY KEY, family_key TEXT NOT NULL, range_verified INTEGER NOT NULL, "
                                   "binding_hash TEXT NOT NULL)")
                connection.execute("CREATE INDEX IF NOT EXISTS source_family_idx ON source_families(family_key)")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def _decode(self, row):
        if row is None:
            return None
        key, fetched_at, payload, digest, family, range_verified, binding_hash = row
        if (not 0 <= self.clock() - fetched_at < STATUTE_CACHE_TTL or not isinstance(payload, str)
                or len(payload.encode("utf-8")) > MAX_SNAPSHOT_BYTES
                or digest != self._digest(key, fetched_at, payload)):
            return None
        value = json.loads(payload)
        if not isinstance(value, list) or len(value) != 2:
            return None
        if family is not None and binding_hash != self._binding(key, family, range_verified, digest):
            family, range_verified = None, 0
        return fetched_at, tuple(value), family, range_verified == 1

    def _read_disk(self, path, key, *, primary):
        if path is None:
            return None
        try:
            if not path.is_file():
                return None
            with closing(self._connect(path, initialize=primary)) as connection, connection:
                if primary:
                    row = connection.execute("SELECT s.cache_key, fetched_at, payload, payload_hash, family_key, range_verified, binding_hash "
                                             "FROM source_snapshots s LEFT JOIN source_families f USING(cache_key) "
                                             "WHERE s.cache_key=?", (key,)).fetchone()
                else:
                    row = connection.execute("SELECT cache_key, fetched_at, payload, payload_hash, NULL, 0, NULL "
                                             "FROM source_snapshots WHERE cache_key=?", (key,)).fetchone()
            return self._decode(row)
        except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
            return None

    def read(self, key, *, family=None):
        with self.lock:
            entry = self.memory.get(key)
            if entry is not None:
                self.memory.move_to_end(key)
                return deepcopy(entry[1])
            if self.refresh:
                self._invalidate(key, family)
                return None
            entry = self._read_disk(self.path, key, primary=True)
            if entry is None:
                entry = self._read_disk(self.legacy_path, key, primary=False)
                if entry is not None:
                    # 旧案卷的精确成功快照进入共享缓存时仍按原始取源时间到期。
                    entry = entry[:2] + (family, False)
                    self._write(key, entry)
            if entry is not None:
                self._keep(key, entry)
                return deepcopy(entry[1])
            return None

    def candidates(self, family):
        """返回同法条、请求版本和凭据下可核对有效区间的候选及原取源时间。"""
        with self.lock:
            entries = {key: entry for key, entry in self.memory.items() if entry[2] == family}
            if self.path is not None and not self.refresh:
                try:
                    if self.path.is_file():
                        with closing(self._connect(self.path, initialize=True)) as connection, connection:
                            now = self.clock()
                            rows = connection.execute("SELECT s.cache_key, fetched_at, payload, payload_hash, family_key, range_verified, binding_hash "
                                                      "FROM source_snapshots s JOIN source_families f USING(cache_key) "
                                                      "WHERE family_key=? AND fetched_at>? AND fetched_at<=?",
                                                      (family, now - STATUTE_CACHE_TTL, now)).fetchall()
                        for row in rows:
                            entry = self._decode(row)
                            if entry is None or entry[2] != family:
                                return []
                            entries.setdefault(row[0], entry)
                except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
                    return []
            return [(entry[0], deepcopy(entry[1]), entry[3]) for entry in entries.values()]

    def remember(self, key, value, *, family=None, range_verified=False, persist=True):
        with self.lock:
            entry = self.clock(), value, family, range_verified
            self._keep(key, entry)
            if persist:
                self._write(key, entry)

    def _write(self, key, entry):
        if self.path is None:
            return
        fetched_at, value, family, range_verified = entry
        payload = json.dumps(value, ensure_ascii=False, sort_keys=True)
        if len(payload.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
            return
        try:
            with closing(self._connect(self.path, initialize=True)) as connection, connection:
                digest = self._digest(key, fetched_at, payload)
                write = connection.execute("INSERT INTO source_snapshots VALUES (?, ?, ?, ?) ON CONFLICT(cache_key) "
                                   "DO UPDATE SET fetched_at=excluded.fetched_at, payload=excluded.payload, "
                                   "payload_hash=excluded.payload_hash WHERE excluded.fetched_at>=source_snapshots.fetched_at",
                                   (key, fetched_at, payload, digest))
                if write.rowcount and family is not None:
                    connection.execute("INSERT INTO source_families VALUES (?, ?, ?, ?) ON CONFLICT(cache_key) "
                                       "DO UPDATE SET family_key=excluded.family_key, range_verified=excluded.range_verified, "
                                       "binding_hash=excluded.binding_hash",
                                       (key, family, int(range_verified), self._binding(key, family, int(range_verified), digest)))
                elif write.rowcount:
                    connection.execute("DELETE FROM source_families WHERE cache_key=?", (key,))
                now = self.clock()
                connection.execute("DELETE FROM source_snapshots WHERE fetched_at<=? OR fetched_at>?",
                                   (now - STATUTE_CACHE_TTL, now))
                connection.execute("DELETE FROM source_snapshots WHERE cache_key IN ("
                                   "SELECT cache_key FROM source_snapshots ORDER BY fetched_at DESC LIMIT -1 OFFSET ?)",
                                   (MAX_ENTRIES,))
                connection.execute("DELETE FROM source_families WHERE cache_key NOT IN (SELECT cache_key FROM source_snapshots)")
        except (OSError, sqlite3.Error):
            pass

    def _invalidate(self, key, family):
        # 强制重核跳过旧的日期派生来源，同一请求族只在本轮初次访问时刷新。
        invalidate_family = family is not None and family not in self.invalidated_families
        if invalidate_family:
            self.invalidated_families.add(family)
        for path, primary in ((self.path, True), (self.legacy_path, False)):
            if path is None:
                continue
            try:
                if not path.is_file():
                    continue
                with closing(self._connect(path, initialize=primary)) as connection, connection:
                    if primary and invalidate_family:
                        connection.execute("DELETE FROM source_snapshots WHERE cache_key IN ("
                                           "SELECT cache_key FROM source_families WHERE family_key=?)", (family,))
                        connection.execute("DELETE FROM source_families WHERE family_key=?", (family,))
                    connection.execute("DELETE FROM source_snapshots WHERE cache_key=?", (key,))
                    if primary:
                        connection.execute("DELETE FROM source_families WHERE cache_key=?", (key,))
            except (OSError, sqlite3.Error):
                pass

    @staticmethod
    def _digest(key, fetched_at, payload):
        return sha256(f"{key}\0{fetched_at:.17g}\0{payload}".encode("utf-8")).hexdigest()

    @staticmethod
    def _binding(key, family, range_verified, digest):
        return sha256(f"{key}\0{family}\0{range_verified}\0{digest}".encode("ascii")).hexdigest()

    def _keep(self, key, entry):
        self.memory[key] = deepcopy(entry)
        self.memory.move_to_end(key)
        if len(self.memory) > MAX_ENTRIES:
            self.memory.popitem(last=False)
