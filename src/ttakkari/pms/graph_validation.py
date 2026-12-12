"""Dependency graph validation in O(V + E), independent of database/model I/O."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence


class InvalidGraph(ValueError):
    """Unknown vertex, self edge, or cycle."""


def validate_graph(graph: Mapping[str, Sequence[str]]) -> None:
    # Edges are task -> prerequisite; Kahn's algorithm works in either direction.
    incoming = {node: 0 for node in graph}
    for node, refs in graph.items():
        for ref in refs:
            if ref == node or ref not in incoming:
                raise InvalidGraph("unknown or self predecessor")
            incoming[ref] += 1
    ready = deque(node for node, degree in incoming.items() if degree == 0)
    visited = 0
    while ready:
        node = ready.popleft()
        visited += 1
        for ref in graph[node]:
            incoming[ref] -= 1
            if incoming[ref] == 0:
                ready.append(ref)
    if visited != len(graph):
        raise InvalidGraph("predecessor cycle")
