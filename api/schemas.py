from typing import List, Optional, Dict, Any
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


class TraceEvent(BaseModel):
    stage: str
    detail: Optional[str] = ""
    elapsed: Optional[float] = None


class ChatResponse(BaseModel):
    success: bool = True
    message: str
    category: Optional[str] = None
    routing_reason: Optional[str] = None
    confidence: Optional[float] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    trace: List[TraceEvent] = Field(default_factory=list)
    error: Optional[str] = None
