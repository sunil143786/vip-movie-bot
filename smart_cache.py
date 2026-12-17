"""Bounded, process-local search cache. Never stores authorization decisions."""
import re
import time
from collections import OrderedDict
from copy import deepcopy
from threading import Lock

# Catalogue writes also occur inside CTEs during channel/history indexing.
CATALOGUE_WRITE = re.compile(
    r"\b(?:insert\s+into|update|delete\s+from|truncate(?:\s+table)?|alter\s+table)\s+catalogue\b",
    re.IGNORECASE,
)


class SearchCache:
    def __init__(self, max_entries=256, ttl=30, clock=time.monotonic):
        self.max_entries = max_entries
        self.ttl = ttl
        self.clock = clock
        self._entries = OrderedDict()
        self._generation = 0
        self._lock = Lock()
        self.hits = self.misses = 0

    def lookup(self, key):
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                deadline, value = entry
                if deadline > self.clock():
                    self._entries.move_to_end(key)
                    self.hits += 1
                    return self._generation, deepcopy(value)
                del self._entries[key]
            self.misses += 1
            return self._generation, None

    def save(self, key, generation, value):
        with self._lock:
            # A query that started before an index/write may have stale results.
            if generation != self._generation:
                return
            self._entries[key] = (self.clock() + self.ttl, deepcopy(value))
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._entries.clear()

    def after_write(self, query):
        if CATALOGUE_WRITE.search(query):
            self.invalidate()

    def stats(self):
        with self._lock:
            now = self.clock()
            return self.hits, self.misses, sum(deadline > now for deadline, _ in self._entries.values())
