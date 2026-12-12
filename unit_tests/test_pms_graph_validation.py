from itertools import product

import pytest

from ttakkari.pms.graph_validation import InvalidGraph, validate_graph


def reference_valid(graph):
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


def test_linear_graph_matches_reference_on_all_three_node_graphs():
    nodes = ("a", "b", "c")
    edges = tuple(product(nodes, repeat=2))
    for mask in range(1 << len(edges)):
        graph = {node: [] for node in nodes}
        for i, (node, ref) in enumerate(edges):
            if mask & (1 << i):
                graph[node].append(ref)
        if reference_valid(graph):
            validate_graph(graph)
        else:
            with pytest.raises(InvalidGraph):
                validate_graph(graph)


def test_long_chain_and_unknown_reference():
    graph = {str(i): [str(i - 1)] if i else [] for i in range(2000)}
    validate_graph(graph)
    graph["0"] = ["1999"]
    with pytest.raises(InvalidGraph):
        validate_graph(graph)
    with pytest.raises(InvalidGraph):
        validate_graph({"a": ["missing"]})
