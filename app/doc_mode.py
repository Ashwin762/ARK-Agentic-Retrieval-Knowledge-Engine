from pypdf import PdfReader
from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, SystemMessage
from app.retriever import build_vector_store, retrieve, rerank
from app.evaluator import evaluate_answer
from dotenv import load_dotenv
import os

load_dotenv()

llm = ChatGroq(
    api_key=os.getenv("GROQ_API_KEY"),
    model_name="openai/gpt-oss-120b",
    temperature=0.3  # Lower temperature for factual answers
)

def load_pdf(file_path: str) -> str:
    """Extract all text from a PDF file"""
    reader = PdfReader(file_path)
    full_text = ""
    for page_num, page in enumerate(reader.pages):
        text = page.extract_text()
        if text:
            full_text += f"\n[Page {page_num + 1}]\n{text}"
    return full_text

def chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list:
    """
    Split text into overlapping chunks.
    Overlap ensures we don't lose context at chunk boundaries.
    """
    words = text.split()
    chunks = []
    
    for i in range(0, len(words), chunk_size - overlap):
        chunk = " ".join(words[i:i + chunk_size])
        if chunk:
            chunks.append(chunk)
    
    return chunks

def process_document(file_path: str) -> dict:
    """
    Full pipeline: Load PDF → Chunk → Embed → Store
    """
    print(f"Processing document: {file_path}")
    
    # Extract text
    text = load_pdf(file_path)
    if not text:
        return {"success": False, "message": "Could not extract text from PDF"}
    
    # Chunk the text
    chunks = chunk_text(text)
    print(f"Created {len(chunks)} chunks")
    
    # Build vector store
    build_vector_store(chunks)
    
    return {
        "success": True,
        "message": f"Document processed successfully — {len(chunks)} chunks indexed",
        "chunks": len(chunks),
        "characters": len(text)
    }

def ask_document(question: str) -> dict:
    """
    Answer a question using the uploaded document
    """
    # Retrieve a wider RRF candidate pool, then rerank down to the final top_k
    candidates = retrieve(question, top_k=15)

    if not candidates:
        return {
            "answer": "No document has been uploaded yet. Please upload a PDF first.",
            "sources": [],
            "confidence": 0.0
        }

    results = rerank(question, candidates, top_k=5)

    # Build context from reranked chunks
    context = "\n\n".join([f"[Chunk {r['rank']}]: {r['chunk']}"
                            for r in results])

    # Build prompt
    system_prompt = """You are ARK — a precise document analysis assistant.
Answer the question ONLY based on the provided document context.
If the context doesn't contain enough information to answer,
say 'The document does not contain sufficient information on this topic.'
Always be specific and cite which part of the document you used."""

    user_prompt = f"""Document Context:
{context}

Question: {question}

Answer based strictly on the document context above:"""

    # Generate answer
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

    # Check for knowledge gap
    knowledge_gap = False
    gap_message = ""
    if "does not contain" in response.content.lower() or \
       "not enough information" in response.content.lower() or \
       confidence < 0.3:
        knowledge_gap = True
        gap_message = "⚠️ Knowledge Gap Detected: Your document has limited information on this topic. Consider adding more relevant documents."
    
    return {
        "answer": response.content,
        "sources": [r['chunk'][:200] + "..." for r in results[:3]],
        "confidence": confidence,
        "knowledge_gap": knowledge_gap,
        "gap_message": gap_message
    }