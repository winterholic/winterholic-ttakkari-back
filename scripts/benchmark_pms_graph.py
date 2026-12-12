#!/usr/bin/env python3
"""Microbenchmark only: graph traversal, not API/DB/model end-to-end latency."""
from __future__ import annotations

from itertools import product
from statistics import median
from time import perf_counter

from ttakkari.pms.graph_validation import InvalidGraph, validate_graph


def reference_valid(graph):
    # Mirrors the old per-node traversal, excluding the repeated UUID conversion
    # and graph construction. This intentionally understates old total overhead.
    for node, refs in graph.items():
        stack = list(refs)
        seen = set()
        while stack:
            ref = stack.pop()
            if ref == node or ref not in graph:
                return False
            if ref not in seen:
                seen.add(ref)
                stack.extend(graph[ref])
    return True


def checked(graph):
    try:
        validate_graph(graph)
    except InvalidGraph:
        return False
    return True


def elapsed_ms(fn, graph):
    samples = []
    for _ in range(5):
        start = perf_counter()
        assert fn(graph)
        samples.append((perf_counter() - start) * 1000)
    return median(samples)


def main():
    nodes = ("a", "b", "c")
    edges = tuple(product(nodes, repeat=2))
    for mask in range(1 << len(edges)):
        graph = {node: [] for node in nodes}
        for i, (node, ref) in enumerate(edges):
            if mask & (1 << i):
                graph[node].append(ref)
        assert checked(graph) == reference_valid(graph)
    print("exhaustive: 512/512")
    assert not checked({"a": ["missing"]})
    for n in (100, 500, 2000):
        graph = {str(i): [str(i - 1)] if i else [] for i in range(n)}
        old, new = elapsed_ms(reference_valid, graph), elapsed_ms(checked, graph)
        print(f"{n}: old traversal {old:.3f} ms, new {new:.3f} ms, ratio {old/new:.1f}x")


if __name__ == "__main__":
    main()
