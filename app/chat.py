from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from dotenv import load_dotenv
import os

load_dotenv()

# Initialize the LLM
llm = ChatGroq(
    api_key=os.getenv("GROQ_API_KEY"),
    model_name="llama-3.3-70b-versatile",
    temperature=0.7
)

# This stores conversation history
chat_history = []

SYSTEM_PROMPT = """You are ARK — Agentic Retrieval & Knowledge Engine. 
You are a smart, helpful AI assistant. You can chat casually, answer 
questions, explain concepts clearly, and help with research. 
You are honest — if you don't know something, you say so instead of 
making things up. Keep responses clear and conversational."""

def chat(user_message: str) -> str:
    """
    Send a message to ARK and get a response.
    Maintains full conversation history.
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
    
    # Get response from LLM
    response = llm.invoke(messages)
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