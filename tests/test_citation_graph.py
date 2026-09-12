import os
import pytest
import networkx as nx
from unittest.mock import MagicMock, patch

from app.knowledge_graph import (
    _salvage_truncated_json,
    _extract_citation_relations,
    build_citation_graph,
    merge_citation_graph,
    get_citation_lineage,
    get_citation_stats,
    render_graph_png,
)


# =====================================================================
# Unit Tests — Extraction & JSON Parsing (Offline / Mocked)
# =====================================================================

class TestCitationExtractionParsing:
    def test_extract_citation_relations_clean_json(self):
        sample_response = MagicMock()
        sample_response.content = """{
            "entities": ["Attention Is All You Need", "Vaswani et al.", "Bahdanau et al."],
            "relations": [
                {"source": "Attention Is All You Need", "target": "Vaswani et al.", "type": "authored-by"},
                {"source": "Attention Is All You Need", "target": "Bahdanau et al.", "type": "cites"}
            ]
        }"""
        with patch("app.knowledge_graph.llm") as mock_llm:
            mock_llm.invoke.return_value = sample_response
            result = _extract_citation_relations("Sample academic text...")
            assert len(result["entities"]) == 3
            assert len(result["relations"]) == 2
            assert result["relations"][0] == {
                "source": "Attention Is All You Need",
                "target": "Vaswani et al.",
                "type": "authored-by",
            }
            assert result["relations"][1] == {
                "source": "Attention Is All You Need",
                "target": "Bahdanau et al.",
                "type": "cites",
            }

    def test_extract_citation_relations_with_markdown_code_fences(self):
        sample_response = MagicMock()
        sample_response.content = """```json
        {
            "entities": ["BERT", "Devlin et al.", "Transformer"],
            "relations": [
                {"source": "BERT", "target": "Devlin et al.", "type": "authored-by"},
                {"source": "BERT", "target": "Transformer", "type": "derived-from"}
            ]
        }
        ```"""
        with patch("app.knowledge_graph.llm") as mock_llm:
            mock_llm.invoke.return_value = sample_response
            result = _extract_citation_relations("Text mentioning BERT...")
            assert "BERT" in result["entities"]
            assert len(result["relations"]) == 2
            assert result["relations"][1]["type"] == "derived-from"

    def test_extract_citation_relations_truncated_json_salvage(self):
        sample_response = MagicMock()
        sample_response.content = """{
            "entities": ["ResNet", "He et al."],
            "relations": [
                {"source": "ResNet", "target": "He et al.", "type": "authored-by"}"""
        with patch("app.knowledge_graph.llm") as mock_llm:
            mock_llm.invoke.return_value = sample_response
            result = _extract_citation_relations("Text about ResNet...")
            assert "ResNet" in result["entities"]
            assert len(result["relations"]) == 1
            assert result["relations"][0]["type"] == "authored-by"

    def test_extract_citation_relations_llm_exception_fallback(self):
        with patch("app.knowledge_graph.llm") as mock_llm:
            mock_llm.invoke.side_effect = RuntimeError("Groq API Timeout")
            result = _extract_citation_relations("Any text chunk")
            assert result == {"entities": [], "relations": []}

    def test_extract_citation_relations_filters_invalid_relations(self):
        sample_response = MagicMock()
        sample_response.content = """{
            "entities": ["Paper A", "Paper B"],
            "relations": [
                {"source": "Paper A", "target": "Paper B", "type": "cites"},
                {"source": "", "target": "Paper B", "type": "cites"},
                {"source": "Paper A", "target": null, "type": "cites"},
                "invalid string relation"
            ]
        }"""
        with patch("app.knowledge_graph.llm") as mock_llm:
            mock_llm.invoke.return_value = sample_response
            result = _extract_citation_relations("Sample text")
            assert len(result["relations"]) == 1
            assert result["relations"][0]["source"] == "Paper A"


# =====================================================================
# Unit Tests — Graph Construction & Deduplication (Offline / Mocked)
# =====================================================================

class TestCitationGraphBuilder:
    def test_build_citation_graph_constructs_nodes_and_edges(self):
        mock_extracted = [
            {
                "entities": ["Transformer", "Vaswani et al.", "Bahdanau et al."],
                "relations": [
                    {"source": "Transformer", "target": "Vaswani et al.", "type": "authored-by"},
                    {"source": "Transformer", "target": "Bahdanau et al.", "type": "cites"}
                ]
            },
            {
                "entities": ["BERT", "Devlin et al.", "transformer"],
                "relations": [
                    {"source": "BERT", "target": "Devlin et al.", "type": "authored-by"},
                    {"source": "BERT", "target": "transformer", "type": "derived-from"}
                ]
            }
        ]

        with patch("app.knowledge_graph._extract_citation_relations", side_effect=mock_extracted):
            graph = build_citation_graph(["chunk1", "chunk2"])

            assert isinstance(graph, nx.Graph)
            assert graph.number_of_nodes() == 5  # Transformer (deduped), Vaswani, Bahdanau, BERT, Devlin
            assert graph.number_of_edges() == 4

            # Verify edge data
            edge_data = graph.get_edge_data("Transformer", "Vaswani et al.")
            assert edge_data is not None
            assert edge_data["type"] == "authored-by"
            assert edge_data["source"] == "Transformer"
            assert edge_data["target"] == "Vaswani et al."

            derived_data = graph.get_edge_data("BERT", "Transformer")
            assert derived_data is not None
            assert derived_data["type"] == "derived-from"
            assert derived_data["source"] == "BERT"
            assert derived_data["target"] == "Transformer"

    def test_build_citation_graph_empty_chunks(self):
        graph = build_citation_graph([])
        assert isinstance(graph, nx.Graph)
        assert graph.number_of_nodes() == 0
        assert graph.number_of_edges() == 0

    def test_build_citation_graph_caps_chunks_to_max(self):
        chunks = [f"chunk {i}" for i in range(25)]
        mock_extract = MagicMock(return_value={"entities": [], "relations": []})

        with patch("app.knowledge_graph._extract_citation_relations", mock_extract):
            build_citation_graph(chunks, max_chunks=10)
            assert mock_extract.call_count == 10


# =====================================================================
# Unit Tests — Graph Merging & Lineage Queries (Offline)
# =====================================================================

class TestCitationGraphOperations:
    def test_merge_citation_graph(self):
        base_graph = nx.Graph()
        base_graph.add_node("Transformer")
        base_graph.add_node("Attention Mechanism")
        base_graph.add_edge("Transformer", "Attention Mechanism", type="related_to")

        citation_graph = nx.Graph()
        citation_graph.add_node("Transformer")
        citation_graph.add_node("Vaswani et al.")
        citation_graph.add_edge("Transformer", "Vaswani et al.", type="authored-by", source="Transformer", target="Vaswani et al.")

        merged = merge_citation_graph(base_graph, citation_graph)

        assert merged.number_of_nodes() == 3
        assert merged.number_of_edges() == 2
        assert merged.get_edge_data("Transformer", "Attention Mechanism")["type"] == "related_to"
        assert merged.get_edge_data("Transformer", "Vaswani et al.")["type"] == "authored-by"

    def test_merge_citation_graph_with_none_inputs(self):
        g = nx.Graph()
        g.add_node("A")
        assert merge_citation_graph(g, None).number_of_nodes() == 1
        assert merge_citation_graph(None, g).number_of_nodes() == 1
        assert merge_citation_graph(None, None).number_of_nodes() == 0

    def test_merge_citation_graph_combines_chunk_indices_union(self):
        """
        When the same entity exists in both base and citation graphs, its
        chunk_indices must be combined into a sorted deduplicated union, and
        citation-specific attributes preserved without clobbering base attributes.
        """
        base_graph = nx.Graph()
        base_graph.add_node("Transformer", chunk_indices=[0, 2], base_attr="base_val", label="arch")
        base_graph.add_node("Attention", chunk_indices=[0])

        citation_graph = nx.Graph()
        citation_graph.add_node("Transformer", chunk_indices=[1, 2, 4], cite_attr="cite_val", label="paper")
        citation_graph.add_node("Vaswani et al.", chunk_indices=[1])

        merged = merge_citation_graph(base_graph, citation_graph)

        # Entity in both graphs: chunk_indices is the sorted union of [0, 2] and [1, 2, 4] -> [0, 1, 2, 4]
        assert merged.nodes["Transformer"]["chunk_indices"] == [0, 1, 2, 4]
        # Base attributes must not be clobbered
        assert merged.nodes["Transformer"]["base_attr"] == "base_val"
        assert merged.nodes["Transformer"]["label"] == "arch"
        # Citation-specific attributes not on base node must be preserved
        assert merged.nodes["Transformer"]["cite_attr"] == "cite_val"

        # Entity only in base graph
        assert merged.nodes["Attention"]["chunk_indices"] == [0]

        # Entity only in citation graph
        assert merged.nodes["Vaswani et al."]["chunk_indices"] == [1]

    def test_get_citation_lineage(self):
        graph = nx.Graph()
        graph.add_edge("RoBERTa", "Liu et al.", type="authored-by", source="RoBERTa", target="Liu et al.")
        graph.add_edge("RoBERTa", "BERT", type="derived-from", source="RoBERTa", target="BERT")
        graph.add_edge("RoBERTa", "GPT-2", type="cites", source="RoBERTa", target="GPT-2")
        graph.add_edge("DeBERTa", "RoBERTa", type="derived-from", source="DeBERTa", target="RoBERTa")
        graph.add_edge("RoBERTa", "General Concept", type="related_to")

        lineage = get_citation_lineage(graph, "RoBERTa")
        assert "Liu et al." in lineage["authors"]
        assert "BERT" in lineage["derived_from"]
        assert "GPT-2" in lineage["cites"]
        assert "DeBERTa" in lineage["derivatives"]

    def test_get_citation_lineage_nonexistent_node(self):
        graph = nx.Graph()
        lineage = get_citation_lineage(graph, "NonExistent")
        assert lineage == {
            "cites": [],
            "cited_by": [],
            "authors": [],
            "derived_from": [],
            "derivatives": [],
        }

    def test_get_citation_stats(self):
        graph = nx.Graph()
        graph.add_edge("Paper A", "Author 1", type="authored-by", source="Paper A", target="Author 1")
        graph.add_edge("Paper A", "Paper B", type="cites", source="Paper A", target="Paper B")
        graph.add_edge("Paper C", "Paper B", type="cites", source="Paper C", target="Paper B")
        graph.add_edge("Paper D", "Paper A", type="derived-from", source="Paper D", target="Paper A")

        stats = get_citation_stats(graph)
        assert stats["total_citation_edges"] == 4
        assert stats["relation_counts"]["cites"] == 2
        assert stats["relation_counts"]["authored-by"] == 1
        assert stats["relation_counts"]["derived-from"] == 1
        assert stats["top_cited"][0]["name"] == "Paper B"
        assert stats["top_cited"][0]["citations"] == 2
        assert stats["top_authors"][0]["name"] == "Author 1"
        assert stats["top_authors"][0]["works"] == 1


# =====================================================================
# Unit Tests — Visualization & Styling (Offline)
# =====================================================================

class TestCitationGraphRendering:
    def test_render_graph_png_with_citation_edges(self):
        graph = nx.Graph()
        graph.add_edge("Paper 1", "Paper 2", type="cites", source="Paper 1", target="Paper 2")
        graph.add_edge("Paper 1", "Author 1", type="authored-by", source="Paper 1", target="Author 1")
        graph.add_edge("Paper 3", "Paper 1", type="derived-from", source="Paper 3", target="Paper 1")
        graph.add_edge("Paper 1", "Topic A", type="related_to")

        png_path = render_graph_png(graph)
        assert png_path is not None
        assert os.path.exists(png_path)
        assert os.path.getsize(png_path) > 0

    def test_render_graph_png_empty_graph(self):
        graph = nx.Graph()
        assert render_graph_png(graph) is None


# =====================================================================
# Integration Test — Real Live LLM Call (Marked)
# =====================================================================

@pytest.mark.integration
def test_real_groq_citation_extraction():
    groq_api_key = os.getenv("GROQ_API_KEY")
    if not groq_api_key or groq_api_key.startswith("your_"):
        pytest.skip("Skipping live integration test: valid GROQ_API_KEY not set")

    academic_chunk = (
        "We present the Transformer architecture in 'Attention Is All You Need' by Vaswani et al. (2017). "
        "The model dispenses with recurrence and relies entirely on self-attention mechanisms, "
        "building upon and citing the foundational attention mechanisms introduced by Bahdanau et al. (2014). "
        "Later models such as BERT by Devlin et al. (2018) were derived directly from this Transformer architecture."
    )

    result = _extract_citation_relations(academic_chunk)

    assert isinstance(result, dict)
    assert "entities" in result and len(result["entities"]) > 0
    assert "relations" in result and len(result["relations"]) > 0

    rel_types = {r.get("type") for r in result["relations"] if isinstance(r, dict)}
    assert any(t in rel_types for t in ["cites", "authored-by", "derived-from"])
