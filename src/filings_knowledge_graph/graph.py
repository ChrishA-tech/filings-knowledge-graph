"""A small provenance carrying knowledge graph.

Design note: nodes are keyed by stable identifiers where the source
provides one (CIK for companies and people, accession number for
filings). Names are attributes, never primary keys, because names
repeat and change. Every edge carries the source URL it came from
and, for filing level facts, the accession number.
"""

from collections import defaultdict, deque
from dataclasses import dataclass, field


@dataclass
class Node:
    node_id: str
    kind: str
    label: str
    attributes: dict = field(default_factory=dict)
    aliases: set = field(default_factory=set)

    def to_dict(self):
        return {
            "id": self.node_id,
            "kind": self.kind,
            "label": self.label,
            "attributes": self.attributes,
            "aliases": sorted(self.aliases),
        }


@dataclass
class Edge:
    source: str
    relation: str
    target: str
    source_url: str
    accession: str = ""
    attributes: dict = field(default_factory=dict)

    def key(self):
        return (self.source, self.relation, self.target, self.accession)

    def to_dict(self):
        return {
            "source": self.source,
            "relation": self.relation,
            "target": self.target,
            "source_url": self.source_url,
            "accession": self.accession,
            "attributes": self.attributes,
        }


class Graph:
    def __init__(self):
        self.nodes = {}
        self.edges = []
        self._edge_keys = set()
        self.merged_nodes = 0
        self.duplicate_edges_suppressed = 0

    def add_node(self, node_id, kind, label, attributes=None):
        existing = self.nodes.get(node_id)
        if existing is not None:
            self.merged_nodes += 1
            if label and label != existing.label:
                existing.aliases.add(label)
            for key, value in (attributes or {}).items():
                existing.attributes.setdefault(key, value)
            return existing
        node = Node(node_id, kind, label, dict(attributes or {}))
        self.nodes[node_id] = node
        return node

    def add_edge(self, source, relation, target, source_url, accession="", attributes=None):
        edge = Edge(source, relation, target, source_url, accession, dict(attributes or {}))
        if edge.key() in self._edge_keys:
            self.duplicate_edges_suppressed += 1
            return None
        self._edge_keys.add(edge.key())
        self.edges.append(edge)
        return edge

    def neighbours(self, node_id):
        result = []
        for edge in self.edges:
            if edge.source == node_id:
                result.append({"relation": edge.relation, "direction": "out", "node": edge.target})
            elif edge.target == node_id:
                result.append({"relation": edge.relation, "direction": "in", "node": edge.source})
        return sorted(result, key=lambda item: (item["relation"], item["node"]))

    def degree(self):
        counts = defaultdict(int)
        for edge in self.edges:
            counts[edge.source] += 1
            counts[edge.target] += 1
        return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))

    def shortest_path(self, start, goal):
        """Breadth first search over undirected edges. Returns node ids or []."""
        if start not in self.nodes or goal not in self.nodes:
            return []
        queue = deque([start])
        parent = {start: None}
        adjacency = defaultdict(list)
        for edge in self.edges:
            adjacency[edge.source].append(edge.target)
            adjacency[edge.target].append(edge.source)
        while queue:
            current = queue.popleft()
            if current == goal:
                break
            for nxt in sorted(adjacency[current]):
                if nxt not in parent:
                    parent[nxt] = current
                    queue.append(nxt)
        if goal not in parent:
            return []
        path = []
        node = goal
        while node is not None:
            path.append(node)
            node = parent[node]
        return list(reversed(path))

    def timeline(self, company_id):
        """Filing events for one company, oldest first."""
        events = []
        for edge in self.edges:
            if edge.source == company_id and edge.relation == "FILED":
                node = self.nodes[edge.target]
                events.append(
                    {
                        "date": node.attributes.get("filing_date", ""),
                        "form": node.attributes.get("form", ""),
                        "accession": node.attributes.get("accession", ""),
                        "node": node.node_id,
                    }
                )
        return sorted(events, key=lambda item: (item["date"], item["accession"]))

    def counts_by_kind(self):
        counts = defaultdict(int)
        for node in self.nodes.values():
            counts[node.kind] += 1
        return dict(sorted(counts.items()))

    def counts_by_relation(self):
        counts = defaultdict(int)
        for edge in self.edges:
            counts[edge.relation] += 1
        return dict(sorted(counts.items()))

    def to_dict(self):
        return {
            "nodes": [self.nodes[key].to_dict() for key in sorted(self.nodes)],
            "edges": [edge.to_dict() for edge in self.edges],
        }
