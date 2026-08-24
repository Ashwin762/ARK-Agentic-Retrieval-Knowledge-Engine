"""
Tests knowledge_graph.py's pure, LLM-free helper functions directly:
_salvage_truncated_json() (JSON recovery for truncated LLM responses)
and expand_query_with_graph() (graph-based query expansion). Neither
makes any network/LLM call, so these run against real inputs, not
mocks.
"""

import networkx as nx

from app.knowledge_graph import _salvage_truncated_json, expand_query_with_graph


# ── _salvage_truncated_json ──────────────────────────────────────────

def test_salvage_recovers_when_truncated_mid_second_relation():
    """
    Reconstructs the real failure mode hit earlier: the LLM's JSON response
    for entity/relation extraction got cut off mid-string inside the
    SECOND relation object (token limit), leaving the first relation
    fully formed. Salvage should recover the first relation and drop the
    incomplete second one, producing valid JSON.
    """
    truncated = (
        '{"entities": ["Python", "Django", "Flask"], '
        '"relations": [{"source": "Python", "target": "Django", "type": "used_by"}, '
        '{"source": "Python", "target": "Flask", "type": "used'
    )

    result = _salvage_truncated_json(truncated)

    assert result is not None
    assert result["entities"] == ["Python", "Django", "Flask"]
    assert result["relations"] == [{"source": "Python", "target": "Django", "type": "used_by"}]


def test_salvage_recovers_when_truncated_immediately_after_first_relation():
    """A minimal single-relation truncation: cut off right after entities and one full relation."""
    truncated = (
        '{"entities": ["A", "B"], "relations": [{"source": "A", "target": "B", "type": "related_to"}'
    )
    result = _salvage_truncated_json(truncated)

    assert result is not None
    assert result["entities"] == ["A", "B"]
    assert result["relations"] == [{"source": "A", "target": "B", "type": "related_to"}]


def test_salvage_fails_cleanly_with_no_closing_brace_at_all():
    """Truncated so early there's not even one complete '}' -> no salvage is possible."""
    truncated = '{"entities": ["Python", "Djan'
    assert _salvage_truncated_json(truncated) is None


def test_salvage_fails_cleanly_on_malformed_json_unrelated_to_truncation():
    """
    A trailing comma before ']' is invalid JSON regardless of truncation —
    salvage finds a '}' to anchor on, but the result still doesn't parse,
    and the function must fail cleanly (return None) rather than raise.
    """
    malformed = '{"entities": ["Python",], "relations": []}'
    assert _salvage_truncated_json(malformed) is None


def test_salvage_ignores_braces_inside_string_values():
    """
    Brace-like characters inside string values must not confuse the bracket
    stack. Truncation happens after the first relation is fully (and
    validly) closed, so the last '}' found is a genuine structural brace —
    not one of the stray '}' characters inside "System {X}" itself.
    """
    truncated = (
        '{"entities": ["System {X}"], '
        '"relations": [{"source": "System {X}", "target": "Y", "type": "contains"}, '
        '{"source": "Y", "target": "Z", "type": "uses'
    )
    result = _salvage_truncated_json(truncated)

    assert result is not None
    assert result["entities"] == ["System {X}"]
    assert result["relations"] == [{"source": "System {X}", "target": "Y", "type": "contains"}]


# ── expand_query_with_graph ──────────────────────────────────────────

def _sample_graph():
    g = nx.Graph()
    g.add_edge("Python", "Guido van Rossum", type="created_by")
    g.add_edge("Python", "Django", type="used_by")
    g.add_edge("Python", "Flask", type="used_by")
    g.add_edge("Python", "NumPy", type="used_by")
    g.add_edge("Django", "Web Development", type="related_to")
    g.add_edge("NumPy", "Scientific Computing", type="related_to")
    g.add_edge("NumPy", "Pandas", type="related_to")
    return g


def test_expand_query_returns_top_neighbors_by_degree_for_matching_query():
    graph = _sample_graph()
    result = expand_query_with_graph("What is Python used for?", graph)
    # Python's neighbors by degree desc: NumPy(3), Django(2), then Guido/Flask tied at 1
    # (stable sort preserves insertion order among ties) -> top 3 = NumPy, Django, Guido
    assert result == ["NumPy", "Django", "Guido van Rossum"]


def test_expand_query_matches_substring_within_a_word():
    graph = _sample_graph()
    result = expand_query_with_graph("Explain Pythonic idioms", graph)
    assert result == ["NumPy", "Django", "Guido van Rossum"]


def test_expand_query_returns_empty_list_for_non_matching_query():
    graph = _sample_graph()
    assert expand_query_with_graph("Tell me about cooking recipes", graph) == []


def test_expand_query_returns_empty_list_for_none_graph():
    assert expand_query_with_graph("What is Python used for?", None) == []


def test_expand_query_returns_empty_list_for_empty_graph():
    assert expand_query_with_graph("What is Python used for?", nx.Graph()) == []


def test_expand_query_excludes_other_matched_nodes_from_results():
    """If the query mentions two graph entities directly, neither should appear in its own expansion."""
    graph = _sample_graph()
    result = expand_query_with_graph("How does Python relate to Django?", graph)
    assert "Python" not in result
    assert "Django" not in result
