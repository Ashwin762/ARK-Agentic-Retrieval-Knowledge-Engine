"""
Minimal multimodal image ingestion via a Groq vision model.

Isolated from the rest of ARK: nothing here is imported by retriever.py,
evaluator.py, doc_mode.py, knowledge_graph.py, or mcp_client.py, and this
module does not touch the vector store / RAG pipeline. Image descriptions
are returned to the caller only — not embedded or indexed (that's a
future integration step).
"""

import base64
import mimetypes
import os

from dotenv import load_dotenv
from groq import Groq

load_dotenv()

# qwen/qwen3.6-27b is the only vision-capable model on this Groq key
# (the models endpoint lists it with input_modalities: ["text", "image"] —
# no llama-4-scout or llava variant is available on this account).
VISION_MODEL = "qwen/qwen3.6-27b"

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg"}

client = Groq(api_key=os.getenv("GROQ_API_KEY"))

DEFAULT_PROMPT = (
    "Describe this image in detail and factually. Cover: what objects or "
    "subjects are visible, any text visible in the image (transcribe it "
    "exactly as shown), and if it's a chart, diagram, or graph, explain "
    "what it shows."
)


def describe_image(image_path: str, question: str = None) -> str:
    """
    Sends an image to the Groq vision model and returns a factual
    description of its content as plain text. If `question` is given,
    that specific question is asked about the image instead of the
    default description prompt (image + question go in one API call).

    Never raises — returns a clear error string on any failure (missing
    file, unsupported format, API error).
    """
    try:
        if not os.path.exists(image_path):
            return f"Error: image file not found at '{image_path}'"

        ext = os.path.splitext(image_path)[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            return f"Error: unsupported image format '{ext}' — please use PNG or JPG."

        mime_type = mimetypes.guess_type(image_path)[0] or "image/png"

        with open(image_path, "rb") as f:
            b64_image = base64.b64encode(f.read()).decode("utf-8")

        prompt = question.strip() if question and question.strip() else DEFAULT_PROMPT

        response = client.chat.completions.create(
            model=VISION_MODEL,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64_image}"}},
                ],
            }],
            temperature=0.2,
            max_tokens=1024,
            # This is a reasoning-capable model; without this it can burn the
            # whole token budget on hidden <think> content and return nothing.
            reasoning_effort="none",
        )

        content = response.choices[0].message.content
        return content.strip() if content else "The vision model returned an empty response."

    except Exception as e:
        return f"Error: failed to analyze image — {type(e).__name__}: {e}"
