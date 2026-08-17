import time

def timed(label, fn):
    print(f"[{label}] starting...")
    t0 = time.time()
    try:
        result = fn()
        print(f"[{label}] OK — {time.time()-t0:.1f}s")
        return result
    except Exception as e:
        print(f"[{label}] FAILED after {time.time()-t0:.1f}s — {e}")
        return None

# 1. Embedding model load (checks HF download / local cache)
def test_embedder():
    from sentence_transformers import SentenceTransformer
    m = SentenceTransformer("all-MiniLM-L6-v2")
    return m.encode(["test sentence"])
timed("Embedding model", test_embedder)

# 2. Groq connectivity (checks API key / network / rate limit)
def test_groq():
    from langchain_groq import ChatGroq
    from langchain_core.messages import HumanMessage
    import os
    from dotenv import load_dotenv
    load_dotenv()
    llm = ChatGroq(model="openai/gpt-oss-120b", groq_api_key=os.getenv("GROQ_API_KEY"), timeout=15)
    return llm.invoke([HumanMessage(content="Say hi in 3 words")])
timed("Groq call", test_groq)

# 3. Evaluator (the thing we just wired in)
def test_evaluator():
    from app.evaluator import evaluate_answer
    return evaluate_answer("What is 2+2?", "4", "2+2 equals 4.")
timed("Evaluator (2nd Groq call)", test_evaluator)