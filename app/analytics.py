import json
import os
from datetime import datetime

ANALYTICS_FILE = "vector_store/analytics.json"

def _load():
    if os.path.exists(ANALYTICS_FILE):
        with open(ANALYTICS_FILE, "r") as f:
            return json.load(f)
    return {
        "total_queries":       0,
        "chat_queries":        0,
        "doc_queries":         0,
        "web_queries":         0,
        "knowledge_gaps":      0,
        "avg_confidence":      0.0,
        "confidence_history":  [],
        "query_history":       []
    }

def _save(data):
    os.makedirs("vector_store", exist_ok=True)
    with open(ANALYTICS_FILE, "w") as f:
        json.dump(data, f, indent=2)

def log_query(mode: str, query: str,
              confidence: float = 0.0,
              knowledge_gap: bool = False):
    data = _load()

    data["total_queries"] += 1
    data[f"{mode}_queries"] = data.get(f"{mode}_queries", 0) + 1

    if knowledge_gap:
        data["knowledge_gaps"] += 1

    data["confidence_history"].append(confidence)
    data["avg_confidence"] = round(
        sum(data["confidence_history"]) / len(data["confidence_history"]), 2
    )

    data["query_history"].append({
        "time":          datetime.now().strftime("%H:%M:%S"),
        "mode":          mode,
        "query":         query[:60] + "..." if len(query) > 60 else query,
        "confidence":    confidence,
        "knowledge_gap": knowledge_gap
    })

    # Keep only last 50 queries
    data["query_history"] = data["query_history"][-50:]

    _save(data)

def get_analytics():
    return _load()

def reset_analytics():
    _save({
        "total_queries":      0,
        "chat_queries":       0,
        "doc_queries":        0,
        "web_queries":        0,
        "knowledge_gaps":     0,
        "avg_confidence":     0.0,
        "confidence_history": [],
        "query_history":      []
    })