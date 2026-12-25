from collections import deque
from dataclasses import dataclass, field

import networkx as nx


@dataclass
class Traversal:
    reached: dict[str, int] = field(default_factory=dict)
    stopped_healthy: set[str] = field(default_factory=set)
    truncated: bool = False
    truncation_reasons: list[str] = field(default_factory=list)
    unresolved_edges: int = 0


def build_graph(edges: list[tuple[str, str, str]]) -> "nx.DiGraph[str]":
    graph: nx.DiGraph[str] = nx.DiGraph()
    for source, target, verification in edges:
        if verification == "verified":
            graph.add_edge(source, target)
        else:
            graph.add_node(source)
            graph.add_node(target)
    return graph


def walk(
    graph: "nx.DiGraph[str]",
    start: str,
    forward: bool,
    max_hops: int,
    max_nodes: int,
    healthy: frozenset[str] = frozenset(),
) -> Traversal:
    result = Traversal()
    neighbours = graph.successors if forward else graph.predecessors
    queue: deque[tuple[str, int]] = deque([(start, 0)])
    seen = {start}
    while queue:
        node, hops = queue.popleft()
        for neighbour in sorted(neighbours(node)):
            if neighbour in seen:
                continue
            if hops + 1 > max_hops:
                result.truncated = True
                reason = f"hop limit {max_hops} reached at {node}"
                if reason not in result.truncation_reasons:
                    result.truncation_reasons.append(reason)
                continue
            if len(seen) - 1 >= max_nodes:
                result.truncated = True
                if "node limit reached" not in result.truncation_reasons:
                    result.truncation_reasons.append("node limit reached")
                continue
            seen.add(neighbour)
            result.reached[neighbour] = hops + 1
            if neighbour in healthy:
                result.stopped_healthy.add(neighbour)
                continue
            queue.append((neighbour, hops + 1))
    return result


def upstream(
    graph: "nx.DiGraph[str]", start: str, max_hops: int, max_nodes: int, healthy: frozenset[str] = frozenset()
) -> Traversal:
    return walk(graph, start, False, max_hops, max_nodes, healthy)


def downstream(graph: "nx.DiGraph[str]", start: str, max_hops: int = 10, max_nodes: int = 200) -> Traversal:
    return walk(graph, start, True, max_hops, max_nodes)


def connected(graph: "nx.DiGraph[str]", a: str, b: str, healthy: frozenset[str] = frozenset()) -> bool:
    """Whether a failure of one could have reached the other: a directed path that no healthy node interrupts."""
    if a not in graph or b not in graph:
        return False
    open_nodes = graph.subgraph(n for n in graph if n not in healthy or n in {a, b})
    return nx.has_path(open_nodes, a, b) or nx.has_path(open_nodes, b, a)


def share_ancestor(graph: "nx.DiGraph[str]", a: str, b: str) -> bool:
    return a in graph and b in graph and bool(nx.ancestors(graph, a) & nx.ancestors(graph, b))
