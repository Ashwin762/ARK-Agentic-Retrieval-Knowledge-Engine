from typing import Callable, Optional

from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from dotenv import load_dotenv
import os

from app.model_gateway import get_llm, invoke_llm

load_dotenv()

# This stores conversation history
chat_history = []

SYSTEM_PROMPT = """You are ARK — Agentic Retrieval & Knowledge Engine. 
You are a smart, helpful AI assistant. You can chat casually, answer 
questions, explain concepts clearly, and help with research. 
You are honest — if you don't know something, you say so instead of 
making things up. Keep responses clear and conversational."""

def chat(user_message: str, on_token: Optional[Callable[[str], None]] = None) -> str:
    """
    Send a message to ARK and get a response.
    Maintains full conversation history.

    on_token (optional): called with each text delta as the model
    generates it (see app.model_gateway.invoke_llm) -- used by the
    streaming chat endpoint so the UI can render/speak the reply as it's
    produced. None (the default) is byte-for-byte today's behavior: one
    blocking llm.invoke() call, nothing streamed.
    """
    # Build messages list
    messages = [SystemMessage(content=SYSTEM_PROMPT)]

    # Add conversation history
    for msg in chat_history:
        if msg["role"] == "user":
            messages.append(HumanMessage(content=msg["content"]))
        else:
            messages.append(AIMessage(content=msg["content"]))

    # Add current user message
    messages.append(HumanMessage(content=user_message))

    # Get response from LLM via Model Gateway
    llm = get_llm("simple_chat", text_length=len(user_message), temperature=0.7)
    response = invoke_llm(llm, messages, on_token=on_token)
    assistant_reply = response.content
    
    # Save to history
    chat_history.append({"role": "user", "content": user_message})
    chat_history.append({"role": "assistant", "content": assistant_reply})
    
    return assistant_reply

def clear_history():
    """Clear the conversation history"""
    chat_history.clear()

def get_history():
    """Return full chat history"""
    return chat_history