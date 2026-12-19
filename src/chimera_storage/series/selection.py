"""Online parent selection within a bounded, independently decodable interval."""
from dataclasses import dataclass
from functools import cached_property

from . import payload, reader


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
    data: bytes
    depth: int
    ancestors: int

    @cached_property
    def probes(self):
        return _probes(self.data)

    @property
    def cost(self):
        # What the next checkout must decode before its own frame.
        return self.ancestors + len(self.data), self.depth + 1, -self.number


def _representative(base, bases):
    """A repeated original gives identical deltas. Use the cheapest path to it."""
    return min((b for b in bases if b.data == base.data), key=lambda b: b.cost)


def _similar(data, bases):
    if len(bases) == 1:
        return bases[0]
    samples = _probes(data)

    def rank(base):
        shared = len(base.probes & samples)
        # If dense edits leave no matching probes, chronology breaks size
        # ties. Otherwise favor candidates that need fewer prior bytes.
        tie = base.cost if shared else (-base.number,)
        return -shared, abs(len(base.data)-len(data)), tie

    return _representative(min(bases, key=rank), bases)


class Selector:
    def __init__(self, state, policy, strategy, bases, checkpoints, max_ancestor_bytes):
        if policy not in ("numeric", "cold") or strategy not in ("auto", "chunks", "patches"):
            raise ValueError("Unknown policy or strategy")
        if bases not in ("auto", "previous", "all") or checkpoints not in ("adaptive", "fixed"):
            raise ValueError("Unknown base search or checkpoint policy")
        if max_ancestor_bytes is not None and (
                type(max_ancestor_bytes) is not int or max_ancestor_bytes < 0 or checkpoints == "fixed"):
            raise ValueError("An ancestor byte limit requires adaptive checkpoints and a nonnegative integer")
        self.policy = policy
        self.strategy = strategy
        self.bases = bases
        self.adaptive = checkpoints == "adaptive"
        self.limit = max_ancestor_bytes
        self.spacing = state.spacing
        self.count = len(state.rows)
        self.window = []
        if self.count % self.spacing:
            costs = state.replay_costs()
            if bases == "previous":
                self.window.append(Base(self.count, reader.one(state, self.count), *costs[self.count]))
            else:
                def remember(n, data):
                    self.window.append(Base(n, data, *costs[n]))

                reader.walk(state, emit=remember, first=state.start)

    def _choose(self, data):
        if self.count % self.spacing == 0:
            return None, payload.independent(data, self.policy), "interval", 0
        eligible = [b for b in self.window if self.limit is None or b.cost[0] <= self.limit]
        if not eligible:
            return None, payload.independent(data, self.policy), "replay_limit", 0
        repeats = [b for b in eligible if b.data == data]
        if repeats:
            base = min(repeats, key=lambda b: b.cost)
            return base, payload.Candidate(payload.ALIAS, b"", len(data), 0), "repeat", 0

        full = payload.independent(data, self.policy) if self.adaptive else None

        def delta(base):
            return payload.dependent(data, base.data, self.policy, self.strategy)

        # Always price the immediate predecessor if it fits. With a replay
        # budget it may be ineligible, so use a similar earlier save instead.
        if self.bases == "auto" and eligible[-1].number != self.count:
            eligible = [_similar(data, eligible)]
        elif self.bases == "auto":
            # Equivalent originals give the same encodings. Pick the cheaper
            # path and preserve the other trial for a genuinely different take.
            previous = _representative(eligible[-1], eligible)
            eligible = [b for b in eligible if b.data != previous.data] + [previous]
        best = eligible[-1]
        winner = delta(best)
        tested = 1
        others = eligible[:-1]
        quick = False
        if self.bases == "auto" and others:
            # If the predecessor already compresses very well, test just its
            # winning patch layout for a cheaper or shallower alternate.
            quick = (full is not None and len(winner.blob) * 64 <= len(full.blob)
                     and payload.kind(winner.tag, True) == "patch")
            others = [_similar(data, others)]
        for base in others:
            candidate = payload.same_layout(data, base.data, winner.tag) if quick else delta(base)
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
        base, choice, reason, tested = self._choose(data)
        if base is None or self.bases == "previous":
            self.window.clear()
        self.count += 1
        ancestors, depth = base.cost[:2] if base else (0, 0)
        self.window.append(Base(self.count, data, depth, ancestors))
        return (base.number if base else 0), choice, dict(
            reason=reason, depth=depth, ancestor_bytes=ancestors, bases_encoded=tested)
