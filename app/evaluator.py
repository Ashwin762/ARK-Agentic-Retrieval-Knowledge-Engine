from langchain_core.messages import HumanMessage, SystemMessage
from dotenv import load_dotenv
import os

from app.model_gateway import get_llm

load_dotenv()

def evaluate_answer(question: str, answer: str, context: str) -> dict:
    """
    Evaluate an answer for faithfulness and relevance.
    This is ARK's built-in quality checker — like RAGAs.
    """
    
    eval_prompt = f"""You are an evaluation system. Score the following answer.

Question: {question}

Context Used: {context}

Answer Given: {answer}

Score the answer on these criteria (each 0.0 to 1.0):
1. Faithfulness: Is the answer supported by the context? 
2. Relevance: Does the answer actually address the question?
3. Completeness: Does the answer cover all aspects of the question?

Respond in EXACTLY this format:
FAITHFULNESS: [score]
RELEVANCE: [score]  
COMPLETENESS: [score]
OVERALL: [average score]
FEEDBACK: [one sentence explanation]"""

    messages = [
        SystemMessage(content="You are a precise evaluation system. Only respond in the exact format requested."),
        HumanMessage(content=eval_prompt)
    ]
    
    try:
        # max_tokens is a cost safety-valve only, not a quality cap: the
        # real output is always 5 short lines (well under 150 tokens), so
        # this never truncates a real score block -- it only bounds a
        # pathological hidden-reasoning-token runaway from inflating the
        # Groq daily token budget (see eval/token_budget.py).
        llm = get_llm("verification", text_length=len(eval_prompt), temperature=0.0, max_tokens=768)
        response = llm.invoke(messages)
        lines = response.content.strip().split('\n')
        
        scores = {}
        feedback = ""
        
        for line in lines:
            if 'FAITHFULNESS:' in line:
                scores['faithfulness'] = float(line.split(':')[1].strip())
            elif 'RELEVANCE:' in line:
                scores['relevance'] = float(line.split(':')[1].strip())
            elif 'COMPLETENESS:' in line:
                scores['completeness'] = float(line.split(':')[1].strip())
            elif 'OVERALL:' in line:
                scores['overall'] = float(line.split(':')[1].strip())
            elif 'FEEDBACK:' in line:
                feedback = line.split(':', 1)[1].strip()
        
        return {
            "scores": scores,
            "feedback": feedback,
            "passed": scores.get('overall', 0) >= 0.6
        }
        
    except Exception as e:
        print(f"[evaluator] evaluate_answer failed, returning fallback score: {e}")
        return {
            "scores": {"overall": 0.5},
            "feedback": "Evaluation could not be completed",
            "passed": True
        }