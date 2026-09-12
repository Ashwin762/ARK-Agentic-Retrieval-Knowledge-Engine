"""
ARK Engine Adapter.
A thin adapter connecting the FastAPI layer to the existing ARK orchestrator.
Does NOT implement or duplicate any retrieval, reasoning, or execution logic.
"""

import time
import logging
from typing import List, Dict, Any, Optional

from app.orchestrator import route_and_execute, HISTORY_MESSAGE_CAP
from app.memory_store import (
    load_semantic_facts,
    extract_semantic_facts,
    save_semantic_facts,
)
from app.trace_store import new_trace_id, save_trace
from app.analytics import log_query

logger = logging.getLogger("ark.api")
MAX_FACTS_IN_ROUTING_CONTEXT = 3


class ARKEngineAdapter:
    """
    Thin adapter that forwards chat requests to ARK's existing orchestrator.route_and_execute.
    """

    def chat(
        self,
        message: str,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        uploaded_file_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes a user request through the unified ARK orchestrator.
        """
        trace_id = new_trace_id()
        trace_events = []
        trace_start = time.time()

        def _on_progress(stage: str, detail: str = ""):
            elapsed = round(time.time() - trace_start, 2)
            trace_events.append({
                "stage": stage,
                "detail": detail or "",
                "elapsed": elapsed,
            })

        # Inject semantic facts into routing context (same pattern as ui/streamlit_app.py)
        fact_turns = []
        try:
            remembered = load_semantic_facts()[-MAX_FACTS_IN_ROUTING_CONTEXT:]
            fact_turns = [
                {"role": "assistant", "content": f"[Remembered fact] {fact}"}
                for fact in remembered
            ]
        except Exception as e:
            logger.warning(f"Could not load semantic facts: {e}")

        # Size recent conversation turns within history cap
        history_list = conversation_history or []
        recent_budget = max(HISTORY_MESSAGE_CAP - len(fact_turns), 0)
        recent_turns = history_list[-recent_budget:] if recent_budget else []
        full_routing_history = fact_turns + recent_turns

        # Call the existing unified orchestrator
        routed = route_and_execute(
            user_input=message,
            uploaded_file_path=uploaded_file_path,
            on_progress=_on_progress,
            conversation_history=full_routing_history,
        )

        category = routed.get("category", "general_chat")
        routing_reason = routed.get("routing_reason", "")
        raw_result = routed.get("result")

        # Map raw result to stable response fields based on category
        final_answer = ""
        confidence = None
        metadata: Dict[str, Any] = {}

        if category in ("document_qa", "web_search"):
            if isinstance(raw_result, dict):
                final_answer = raw_result.get("answer", "")
                confidence = raw_result.get("confidence")
                metadata["sources"] = raw_result.get("sources", [])
                metadata["knowledge_gap"] = raw_result.get("knowledge_gap", False)
                if raw_result.get("gap_message"):
                    metadata["gap_message"] = raw_result.get("gap_message")
                if raw_result.get("sub_questions"):
                    metadata["sub_questions"] = raw_result.get("sub_questions")
            else:
                final_answer = str(raw_result)

        elif category == "image_analysis":
            final_answer = str(raw_result)

        elif category == "code_analysis":
            final_answer = str(raw_result)

        elif category == "data_task":
            if isinstance(raw_result, dict):
                if raw_result.get("success"):
                    final_answer = raw_result.get("output") or "Data task completed successfully."
                else:
                    final_answer = raw_result.get("error") or "Data task failed."
                metadata["attempts"] = raw_result.get("attempts", 1)
                metadata["generated_files"] = raw_result.get("generated_files", [])
                metadata["final_code"] = raw_result.get("final_code", "")
            else:
                final_answer = str(raw_result)

        elif category == "audio_qa":
            if isinstance(raw_result, dict):
                if raw_result.get("success"):
                    final_answer = raw_result.get("answer", "")
                    metadata["transcript"] = raw_result.get("transcript", "")
                    metadata["duration"] = raw_result.get("duration")
                    metadata["language"] = raw_result.get("language")
                else:
                    final_answer = raw_result.get("error") or "Audio processing failed."
            else:
                final_answer = str(raw_result)

        else:  # general_chat
            final_answer = str(raw_result)

        # Best-effort background persistence (never raises to caller)
        try:
            log_query(
                mode=category,
                query=message,
                confidence=confidence if confidence is not None else 0.8,
                knowledge_gap=metadata.get("knowledge_gap", False),
            )
        except Exception as e:
            logger.warning(f"Failed to log query analytics: {e}")

        try:
            new_facts = extract_semantic_facts({"user": message, "assistant": final_answer})
            if new_facts:
                save_semantic_facts(new_facts)
        except Exception as e:
            logger.warning(f"Failed to extract semantic facts: {e}")

        try:
            save_trace(
                trace_id=trace_id,
                category=category,
                query=message,
                events=trace_events or [{"stage": "Completed", "detail": category, "elapsed": round(time.time() - trace_start, 2)}],
                final_result=raw_result if isinstance(raw_result, dict) else {"answer": final_answer},
            )
        except Exception as e:
            logger.warning(f"Failed to save trace: {e}")

        return {
            "success": True,
            "message": final_answer,
            "category": category,
            "routing_reason": routing_reason,
            "confidence": confidence,
            "metadata": metadata,
            "trace": trace_events,
            "error": None,
        }
