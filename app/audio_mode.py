"""
Audio understanding: transcription via Groq's Whisper API, plus
question-answering grounded in the transcript via Model Gateway.

Isolated from the rest of ARK: nothing here is imported by retriever.py,
evaluator.py, doc_mode.py, or knowledge_graph.py.
Transcripts are returned to the caller only -- not embedded or indexed.
"""

import os
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage

from app.model_gateway import get_llm

load_dotenv()

# whisper-large-v3-turbo: Groq's fast Whisper variant, purpose-built for
# low-latency transcription.
WHISPER_MODEL = "whisper-large-v3-turbo"

# Formats Groq's Whisper endpoint documents support.
SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".webm", ".mp4", ".mpeg", ".mpga"}

client = None  # allows test patching if needed


def _get_groq_client():
    if client is not None:
        return client
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        return None
    from groq import Groq
    return Groq(api_key=api_key)


def transcribe_audio(audio_path: str) -> dict:
    """
    Sends an audio file to Groq's Whisper API and returns the transcript.

    Returns on success:
        {"success": True, "text": str, "duration": float | None, "language": str | None}
    Returns on failure (missing file, unsupported format, API error):
        {"success": False, "error": "<clear message>"}
    Never raises.
    """
    try:
        if not os.path.exists(audio_path):
            return {"success": False, "error": f"Audio file not found at '{audio_path}'"}

        ext = os.path.splitext(audio_path)[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            return {
                "success": False,
                "error": f"Unsupported audio format '{ext}' — supported: "
                         f"{', '.join(sorted(SUPPORTED_EXTENSIONS))}",
            }

        groq_client = _get_groq_client()
        if groq_client is None:
            return {"success": False, "error": "GROQ_API_KEY is not set. Audio transcription requires a Groq API key."}

        with open(audio_path, "rb") as f:
            file_bytes = f.read()

        result = groq_client.audio.transcriptions.create(
            model=WHISPER_MODEL,
            file=(os.path.basename(audio_path), file_bytes),
            response_format="verbose_json",
        )

        return {
            "success": True,
            "text": (result.text or "").strip(),
            "duration": getattr(result, "duration", None),
            "language": getattr(result, "language", None),
        }

    except Exception as e:
        return {"success": False, "error": f"Failed to transcribe audio — {type(e).__name__}: {e}"}


def ask_about_audio(question: str, transcript: str) -> dict:
    """
    Answers a question grounded in an audio transcript using Model Gateway.

    Returns {"answer": str}. Never raises -- a failed LLM call degrades
    to an "answer" string explaining the error.
    """
    if not transcript or not transcript.strip():
        return {"answer": "There's no transcript to answer from yet — transcribe the audio first."}

    system_prompt = (
        "You are ARK's audio assistant. Answer the question ONLY based on "
        "the provided audio transcript. If the transcript doesn't contain "
        "enough information to answer, say so clearly instead of guessing."
    )
    user_prompt = f"""Audio Transcript:
{transcript}

Question: {question}

Answer based strictly on the transcript above:"""

    try:
        response = get_llm("answer_generation", text_length=len(transcript)).invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ])
        return {"answer": response.content.strip()}
    except Exception as e:
        return {"answer": f"Error: failed to answer question about the audio — {type(e).__name__}: {e}"}
