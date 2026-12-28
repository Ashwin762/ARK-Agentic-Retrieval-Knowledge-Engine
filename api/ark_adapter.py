"""
ARK Engine Adapter.
A thin adapter connecting the FastAPI layer to the existing ARK orchestrator.
Does NOT implement or duplicate any retrieval, reasoning, or execution logic.
Supports synchronous request/response, Server-Sent Events (SSE) streaming, and structured Evidence/Verification extraction.
"""

import json
import time
import queue
import logging
import threading
from typing import List, Dict, Any, Optional, Generator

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

    def _prepare_routing_history(
        self, conversation_history: Optional[List[Dict[str, Any]]]
    ) -> List[Dict[str, Any]]:
        """
        Injects semantic facts into recent conversation history within history cap.
        Matches the exact logic used in ui/streamlit_app.py.
        """
        fact_turns = []
        try:
            remembered = load_semantic_facts()[-MAX_FACTS_IN_ROUTING_CONTEXT:]
            fact_turns = [
                {"role": "assistant", "content": f"[Remembered fact] {fact}"}
                for fact in remembered
            ]
        except Exception as e:
            logger.warning(f"Could not load semantic facts: {e}")

        history_list = conversation_history or []
        recent_budget = max(HISTORY_MESSAGE_CAP - len(fact_turns), 0)
        recent_turns = history_list[-recent_budget:] if recent_budget else []
        return fact_turns + recent_turns

    def _format_and_persist_result(
        self,
        routed: Dict[str, Any],
        trace_events: List[Dict[str, Any]],
        message: str,
        trace_id: str,
        trace_start: float,
    ) -> Dict[str, Any]:
        """
        Formats raw orchestrator result into standard response shape with structured
        evidence, verification, and knowledge gap details, and triggers best-effort persistence.
        """
        category = routed.get("category", "general_chat")
        routing_reason = routed.get("routing_reason", "")
        raw_result = routed.get("result")

        final_answer = ""
        confidence = None
        evidence: List[Dict[str, Any]] = []
        verification: Optional[Dict[str, Any]] = None
        knowledge_gap: Optional[Dict[str, Any]] = None
        metadata: Dict[str, Any] = {}

        if category == "document_qa":
            if isinstance(raw_result, dict):
                final_answer = raw_result.get("answer", "")
                confidence = raw_result.get("confidence")
                raw_sources = raw_result.get("sources", [])

                # Map document chunk sources into typed EvidenceItem structures
                source_pages = raw_result.get("source_pages") or []
                for i, src in enumerate(raw_sources):
                    if isinstance(src, str):
                        evidence.append({
                            "source_type": "document",
                            "title": f"Document Chunk #{i + 1}",
                            "url": None,
                            "snippet": src,
                            "chunk_index": i + 1,
                            "pages": source_pages[i] if i < len(source_pages) and isinstance(source_pages[i], list) else [],
                        })
                    elif isinstance(src, dict):
                        evidence.append({
                            "source_type": "document",
                            "title": src.get("title", f"Document Chunk #{i + 1}"),
                            "url": src.get("url"),
                            "snippet": src.get("snippet") or src.get("text"),
                            "chunk_index": src.get("chunk_index", i + 1),
                        })

                # Verification metrics from evaluator if present or top-level confidence
                eval_data = raw_result.get("evaluation") or {}
                eval_scores = eval_data.get("scores") or {}
                if confidence is not None or eval_scores:
                    verification = {
                        "confidence": confidence,
                        "faithfulness": eval_scores.get("faithfulness"),
                        "relevance": eval_scores.get("relevance"),
                        "completeness": eval_scores.get("completeness"),
                        "passed": eval_data.get("passed", (confidence is not None and confidence >= 0.6)),
                    }

                # Knowledge gap info
                is_gap = bool(raw_result.get("knowledge_gap", False))
                gap_msg = raw_result.get("gap_message")
                if is_gap or gap_msg:
                    knowledge_gap = {
                        "detected": is_gap,
                        "message": gap_msg or "ARK detected limited evidence for this topic in the active document.",
                    }

                metadata["sources"] = raw_sources
                metadata["knowledge_gap"] = is_gap
                if gap_msg:
                    metadata["gap_message"] = gap_msg
                if raw_result.get("sub_questions"):
                    metadata["sub_questions"] = raw_result.get("sub_questions")
                if raw_result.get("query_type"):
                    metadata["query_type"] = raw_result.get("query_type")
            else:
                final_answer = str(raw_result)

        elif category == "web_search":
            if isinstance(raw_result, dict):
                final_answer = raw_result.get("answer", "")
                confidence = raw_result.get("confidence")
                raw_sources = raw_result.get("sources", [])

                # Map web search sources into typed EvidenceItem structures
                for src in raw_sources:
                    if isinstance(src, dict):
                        evidence.append({
                            "source_type": "web",
                            "title": src.get("title") or "Web Result",
                            "url": src.get("url") or src.get("link"),
                            "snippet": src.get("snippet", ""),
                            "chunk_index": None,
                        })
                    elif isinstance(src, str):
                        evidence.append({
                            "source_type": "web",
                            "title": "Web Source",
                            "url": None,
                            "snippet": src,
                            "chunk_index": None,
                        })

                if confidence is not None:
                    verification = {
                        "confidence": confidence,
                        "faithfulness": None,
                        "relevance": None,
                        "completeness": None,
                        "passed": confidence >= 0.6,
                    }

                is_gap = bool(raw_result.get("knowledge_gap", False))
                gap_msg = raw_result.get("gap_message")
                if is_gap or gap_msg:
                    knowledge_gap = {
                        "detected": is_gap,
                        "message": gap_msg or "Limited search results available.",
                    }

                metadata["sources"] = raw_sources
                metadata["knowledge_gap"] = is_gap
            else:
                final_answer = str(raw_result)

        elif category in ("image_analysis", "code_analysis"):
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
                knowledge_gap=bool(knowledge_gap and knowledge_gap.get("detected")),
            )
        except Exception as e:
            logger.warning(f"Failed to log query analytics: {e}")

        # Memory facts: one extra model call that the reply never needs, so it runs
        # after the reply on a background thread (best-effort, as before).
        def _remember(turn=({"user": message, "assistant": final_answer})):
            try:
                new_facts = extract_semantic_facts(turn)
                if new_facts:
                    save_semantic_facts(new_facts)
            except Exception as e:
                logger.warning(f"Failed to extract semantic facts: {e}")
        # A document answer is about the document, not about the user: nothing durable to
        # remember (the extractor's own rule), so it isn't asked -- one model call saved.
        if category != "document_qa":
            threading.Thread(target=_remember, daemon=True, name="ark-memory").start()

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
            "evidence": evidence,
            "verification": verification,
            "knowledge_gap": knowledge_gap,
            "metadata": metadata,
            "trace": trace_events,
            "error": None,
        }

    def chat(
        self,
        message: str,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        uploaded_file_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Synchronously executes a user request through the unified ARK orchestrator.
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

        full_routing_history = self._prepare_routing_history(conversation_history)

        routed = route_and_execute(
            user_input=message,
            uploaded_file_path=uploaded_file_path,
            on_progress=_on_progress,
            conversation_history=full_routing_history,
        )

        return self._format_and_persist_result(
            routed=routed,
            trace_events=trace_events,
            message=message,
            trace_id=trace_id,
            trace_start=trace_start,
        )

    def chat_stream(
        self,
        message: str,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        uploaded_file_path: Optional[str] = None,
    ) -> Generator[str, None, None]:
        """
        Executes a user request through the unified ARK orchestrator in a background
        thread and yields real-time Server-Sent Events (SSE).
        Thread-safe and completely isolated per request.
        """
        event_queue: queue.Queue = queue.Queue()
        trace_id = new_trace_id()
        trace_events = []
        trace_start = time.time()

        def _on_progress(stage: str, detail: str = ""):
            elapsed = round(time.time() - trace_start, 2)
            event = {
                "stage": stage,
                "detail": detail or "",
                "elapsed": elapsed,
            }
            trace_events.append(event)
            event_queue.put(("progress", event))

        def _on_token(delta: str):
            # Real token-by-token text as the generation call produces
            # it (see app.model_gateway.invoke_llm) -- a NEW SSE event
            # type, additive: the existing "complete" event still carries
            # the full, authoritative final text exactly as before, so a
            # client that ignores "token" events entirely still works
            # unchanged.
            event_queue.put(("token", {"delta": delta}))

        full_routing_history = self._prepare_routing_history(conversation_history)

        def _worker():
            try:
                routed = route_and_execute(
                    user_input=message,
                    uploaded_file_path=uploaded_file_path,
                    on_progress=_on_progress,
                    conversation_history=full_routing_history,
                    on_token=_on_token,
                )
                final_response = self._format_and_persist_result(
                    routed=routed,
                    trace_events=trace_events,
                    message=message,
                    trace_id=trace_id,
                    trace_start=trace_start,
                )
                event_queue.put(("complete", final_response))
            except Exception as exc:
                logger.exception(f"Error in ARK streaming worker: {exc}")
                from app import model_errors
                kind = model_errors.classify(exc)
                event_queue.put((
                    "error",
                    {
                        "success": False,
                        "message": model_errors.MESSAGES[kind] if kind else "ARK execution failed.",
                        "error": model_errors.MESSAGES[kind] if kind else str(exc),
                        "error_kind": kind,
                    },
                ))
            finally:
                event_queue.put(None)  # Sentinel indicating worker completion

        worker_thread = threading.Thread(target=_worker, daemon=True)
        worker_thread.start()

        # Yield SSE stream to client
        while True:
            try:
                item = event_queue.get(timeout=0.5)
                if item is None:
                    break

                event_type, payload = item
                yield f"event: {event_type}\ndata: {json.dumps(payload)}\n\n"
            except queue.Empty:
                if not worker_thread.is_alive():
                    # Thread terminated without emitting sentinel
                    break
                # Lightweight SSE comment to keep connection active during long reasoning steps
                yield ": keepalive\n\n"
