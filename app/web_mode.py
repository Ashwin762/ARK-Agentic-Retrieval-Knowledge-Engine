import requests
from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, SystemMessage
from app.evaluator import evaluate_answer
from dotenv import load_dotenv
import os

load_dotenv()

llm = ChatGroq(
    api_key=os.getenv("GROQ_API_KEY"),
    model_name="llama-3.3-70b-versatile",
    temperature=0.3
)

def web_search(query: str, num_results: int = 5) -> list:
    """
    Search the web using Serper API
    Returns a list of results with title, snippet, and link
    """
    url = "https://google.serper.dev/search"
    
    headers = {
        "X-API-KEY": os.getenv("SERPER_API_KEY"),
        "Content-Type": "application/json"
    }
    
    payload = {
        "q": query,
        "num": num_results
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload)
        data = response.json()
        
        results = []
        if "organic" in data:
            for item in data["organic"][:num_results]:
                results.append({
                    "title": item.get("title", ""),
                    "snippet": item.get("snippet", ""),
                    "link": item.get("link", "")
                })
        return results
        
    except Exception as e:
        print(f"Web search error: {e}")
        return []

def ask_web(question: str) -> dict:
    """
    Answer a question using live web search results
    """
    print(f"Searching web for: {question}")
    
    # Search the web
    search_results = web_search(question)
    
    if not search_results:
        return {
            "answer": "Could not retrieve web search results. Please check your API key.",
            "sources": [],
            "confidence": 0.0
        }
    
    # Build context from search results
    context = ""
    sources = []
    for i, result in enumerate(search_results):
        context += f"\n[Source {i+1}]: {result['title']}\n{result['snippet']}\nURL: {result['link']}\n"
        sources.append({
            "title": result['title'],
            "url": result['link'],
            "snippet": result['snippet']
        })
    
    # Generate answer
    system_prompt = """You are ARK — an intelligent web research assistant.
Answer the question based on the web search results provided.
Always mention which sources you used.
Be accurate, concise, and cite your sources clearly."""

    user_prompt = f"""Web Search Results:
{context}

Question: {question}

Provide a comprehensive answer based on the search results above,
and mention the sources used:"""

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt)
    ]
    
    response = llm.invoke(messages)

    # Score the answer for real using ARK's evaluator (faithfulness/relevance/completeness)
    eval_result = evaluate_answer(question, response.content, context)
    eval_scores = eval_result.get("scores", {})
    faithfulness = eval_scores.get("faithfulness", 0.5)
    relevance    = eval_scores.get("relevance", 0.5)
    completeness = eval_scores.get("completeness", 0.5)
    confidence   = round((faithfulness + relevance + completeness) / 3, 2)

    return {
        "answer": response.content,
        "sources": sources,
        "confidence": confidence
    }