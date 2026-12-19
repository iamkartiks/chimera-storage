"""Choose a verified parent within an absolute checkpoint interval."""
from . import payload, reader


class Selector:
    def __init__(self, state, policy, strategy):
        if policy not in ("numeric", "cold") or strategy not in ("auto", "chunks", "patches"):
            raise ValueError("Unknown policy or strategy")
        self.policy = policy
        self.strategy = strategy
        self.spacing = state.spacing
        self.count = len(state.rows)
        self.previous = reader.one(state, self.count) if self.count % self.spacing else None

    def add(self, data):
        parent = self.count
        if parent % self.spacing == 0:
            parent = 0
            choice = payload.independent(data, self.policy)
        else:
            choice = payload.dependent(data, self.previous, self.policy, self.strategy)
        self.previous = data
        self.count += 1
        return parent, choice
