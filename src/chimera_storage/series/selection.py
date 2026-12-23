"""Online parent selection within a bounded, independently decodable interval."""
from collections import deque
from dataclasses import dataclass, field, replace
from functools import cached_property
from hashlib import sha256
from typing import Optional

from . import payload, reader

DEFAULT_CACHE_BYTES = 64 * 1024**2
TINY_PATCH_RATIO = 64


def _stable_order(parent, data):
    """A cheap hint for patch-first. Reordered blocks can have tiny chunk recipes."""
    width, samples = 64, 12
    if len(data) < width * samples or len(parent) < width * samples:
        return False
    cursor = misses = 0
    for i in range(samples):
        start = i * (len(data) - width) // (samples-1)
        probe = data[start:start+width]
        match = parent.find(probe, cursor)
        if match < 0:
            misses += 1
            if misses > samples // 4 or parent.find(probe, 0, cursor) >= 0:
                return False
        else:
            cursor = match + width
    return True


def _probes(data):
    """Sample nearby content anchors. These hints never authorize a reference."""
    # Power-of-two steps keep the grid stable across small size changes. Local
    # maxima survive small insertions better than samples at exact byte offsets.
    step = max(64, 1 << ((len(data)-1)//64).bit_length())
    result = set()
    for start in range(0, len(data), step):
        stop = min(start + min(step, 512), len(data))
        pos = max(range(start, stop), key=lambda i: data[i:i+4])
        result.add(data[pos:pos+128])
    return result


@dataclass
class Base:
    number: int
    data: Optional[bytes] = field(repr=False)
    depth: int
    ancestors: int

    def __post_init__(self):
        self.size = len(self.data)

    def read(self):
        if self.data is None:
            return reader.one(self._archive, self.number)
        return self.data

    @cached_property
    def digest(self):
        if self.data is None:
            return self._archive.rows[self.number-1].digest
        return sha256(self.data).digest()

    def matches(self, other):
        if self is other:
            return True
        if self.size != other.size:
            return False
        if self.data is None or other.data is None:
            if self.digest != other.digest:
                return False
        # A matching digest only narrows the search. Check bytes even when
        # that means replaying an evicted record from the archive.
        return self.read() == other.read()

    def evict(self, archive, sample):
        if sample and "probes" not in self.__dict__:
            self.probes = _probes(self.data)
        self._archive = archive
        self.data = None

    @cached_property
    def probes(self):
        return _probes(self.read())

    @property
    def cost(self):
        # What the next checkout must decode before its own frame.
        return self.ancestors + self.size, self.depth + 1, -self.number


def _cheapest_match(target, bases):
    """Replay an evicted base only if it can beat the best exact match."""
    best = None
    for candidate in bases:
        if (best is None or candidate.cost < best.cost) and candidate.matches(target):
            best = candidate
    return best


def _similar(data, bases):
    if len(bases) == 1:
        return bases[0]
    samples = _probes(data)

    def rank(base):
        shared = len(base.probes & samples)
        # If dense edits leave no matching probes, chronology breaks size
        # ties. Otherwise favor candidates that need fewer prior bytes.
        tie = base.cost if shared else (-base.number,)
        return -shared, abs(base.size-len(data)), tie

    return _cheapest_match(min(bases, key=rank), bases)


class Selector:
    def __init__(self, state, policy, strategy, bases, checkpoints, max_ancestor_bytes,
                 max_cache_bytes=DEFAULT_CACHE_BYTES):
        if policy not in ("numeric", "cold") or strategy not in ("auto", "chunks", "patches", "patch-first"):
            raise ValueError("Unknown policy or strategy")
        if bases not in ("auto", "previous", "all") or checkpoints not in ("adaptive", "fixed"):
            raise ValueError("Unknown base search or checkpoint policy")
        if max_ancestor_bytes is not None and (
                type(max_ancestor_bytes) is not int or max_ancestor_bytes < 0 or checkpoints == "fixed"):
            raise ValueError("An ancestor byte limit requires adaptive checkpoints and a nonnegative integer")
        if type(max_cache_bytes) is not int or max_cache_bytes < 0:
            raise ValueError("The candidate cache size must be a nonnegative integer")
        self.policy = policy
        self.strategy = strategy
        self.bases = bases
        self.adaptive = checkpoints == "adaptive"
        self.limit = max_ancestor_bytes
        self.spacing = state.spacing
        self.count = len(state.rows)
        self.window = []
        self.cache_limit = max_cache_bytes
        self.resident = deque()
        self.cached_bytes = 0
        # A private view of already written records lets us replay an earlier
        # member of this batch without publishing a receipt or rereading inputs.
        self._readback = replace(state, rows=state.rows.copy())
        if self.count % self.spacing:
            costs = state.replay_costs()

            def remember(n, data):
                self.window.append(Base(n, data, *costs[n]))
                self._cache_latest()

            if bases == "previous":
                remember(self.count, reader.one(state, self.count))
            else:
                reader.walk(state, emit=remember, first=state.start)

    def _cache_latest(self):
        latest = self.window[-1]
        self.resident.append(latest)
        self.cached_bytes += latest.size
        while self.cached_bytes > self.cache_limit:
            oldest = self.resident.popleft()
            oldest.evict(self._readback, self.bases == "auto")
            self.cached_bytes -= oldest.size

    def staged(self, row):
        """Allow eviction only after the immutable payload is readable."""
        self._readback.rows.append(row)
        self._cache_latest()

    def _choose(self, data):
        if self.count % self.spacing == 0:
            return None, payload.independent(data, self.policy), "interval", 0
        eligible = [b for b in self.window if self.limit is None or b.cost[0] <= self.limit]
        if not eligible:
            return None, payload.independent(data, self.policy), "replay_limit", 0
        target = Base(self.count+1, data, 0, 0)
        base = _cheapest_match(target, eligible)
        if base is not None:
            return base, payload.Candidate(payload.ALIAS, b"", len(data), 0), "repeat", 0

        full = payload.independent(data, self.policy) if self.adaptive else None

        def delta(base):
            parent = base.read()
            if self.strategy != "patch-first":
                return payload.dependent(data, parent, self.policy, self.strategy)
            if full is None or self.policy != "numeric" or self.bases == "all":
                return payload.dependent(data, parent, self.policy, "auto")
            # Optional time/space tradeoff. An unmeasured chunk recipe can
            # still win, so never enable this shortcut for automatic mode.
            patch = payload.dependent(data, parent, self.policy, "patches")
            if len(patch.blob) * TINY_PATCH_RATIO <= len(full.blob):
                if _stable_order(parent, data):
                    self.skipped += 1
                    return patch
                self.order_fallbacks += 1
            chunks = payload.dependent(data, parent, self.policy, "chunks")
            return chunks if len(chunks.blob) <= len(patch.blob) else patch

        # Always price the immediate predecessor if it fits. With a replay
        # budget it may be ineligible, so use a similar earlier save instead.
        if self.bases == "auto" and eligible[-1].number != self.count:
            eligible = [_similar(data, eligible)]
        elif self.bases == "auto":
            # Equivalent originals give the same encodings. Pick the cheaper
            # path and preserve the other trial for a genuinely different take.
            previous = _cheapest_match(eligible[-1], eligible)
            eligible = [b for b in eligible if not b.matches(previous)] + [previous]
        best = eligible[-1]
        winner = delta(best)
        tested = 1
        others = eligible[:-1]
        quick = False
        if self.bases == "auto" and others:
            # If the predecessor already compresses very well, test just its
            # winning patch layout for a cheaper or shallower alternate.
            quick = (full is not None and len(winner.blob) * TINY_PATCH_RATIO <= len(full.blob)
                     and payload.kind(winner.tag, True) == "patch")
            others = [_similar(data, others)]
        for base in others:
            candidate = payload.same_layout(data, base.read(), winner.tag) if quick else delta(base)
            if candidate is None:
                continue
            tested += 1
            if (len(candidate.blob), base.cost) < (len(winner.blob), best.cost):
                best, winner = base, candidate
        # Manifest rows have equal size. A tie buys independence for free.
        if full is not None and len(full.blob) <= len(winner.blob):
            return None, full, "full_cost", tested
        reason = "previous" if best.number == self.count else "earlier"
        return best, winner, reason, tested

    def add(self, data):
        self.skipped = 0
        self.order_fallbacks = 0
        base, choice, reason, tested = self._choose(data)
        if base is None or self.bases == "previous":
            self.window.clear()
            self.resident.clear()
            self.cached_bytes = 0
        self.count += 1
        ancestors, depth = base.cost[:2] if base else (0, 0)
        self.window.append(Base(self.count, data, depth, ancestors))
        details = dict(
            reason=reason, depth=depth, ancestor_bytes=ancestors, bases_encoded=tested)
        if self.strategy == "patch-first":
            details["chunk_trials_skipped"] = self.skipped
            details["order_fallbacks"] = self.order_fallbacks
        return (base.number if base else 0), choice, details
