from typing import Literal, List, Optional, Dict, Any
from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: str = Field(..., description="Role: 'user' or 'assistant'")
    content: str = Field(..., description="Text content of the message")
    category: Optional[str] = Field(None, description="Optional category tag from prior turns")


class ChatRequest(BaseModel):
    message: str = Field(..., description="User prompt or question")
    conversation_history: Optional[List[ChatMessage]] = Field(
        default_factory=list,
        description="Recent conversation turns"
    )
    response_style: Optional[Literal["voice"]] = Field(
        default=None,
        description="'voice' adds a short spoken_message next to the full message (Windows assistant). "
                    "The web UI omits it, so its answers are unchanged.",
    )


class TraceEvent(BaseModel):
    stage: str
    detail: Optional[str] = ""
    elapsed: Optional[float] = None


class EvidenceItem(BaseModel):
    source_type: str = Field("document", description="'document' or 'web'")
    title: Optional[str] = None
    url: Optional[str] = None
    snippet: Optional[str] = None
    chunk_index: Optional[int] = None
    pages: List[int] = Field(default_factory=list, description="every page the cited chunk covers")


class VerificationMetrics(BaseModel):
    confidence: Optional[float] = None
    faithfulness: Optional[float] = None
    relevance: Optional[float] = None
    completeness: Optional[float] = None
    passed: Optional[bool] = None


class KnowledgeGapInfo(BaseModel):
    detected: bool = False
    message: Optional[str] = None


class ChatResponse(BaseModel):
    success: bool = True
    message: str
    category: Optional[str] = None
    routing_reason: Optional[str] = None
    confidence: Optional[float] = None
    evidence: List[EvidenceItem] = Field(default_factory=list)
    verification: Optional[VerificationMetrics] = None
    knowledge_gap: Optional[KnowledgeGapInfo] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    trace: List[TraceEvent] = Field(default_factory=list)
    error: Optional[str] = None
    spoken_message: Optional[str] = None  # only with response_style="voice"
