"""
Multimodal image ingestion via Model Gateway provider abstraction.

Supports image analysis through the active provider (Groq vision model or Ollama multimodal model).
Image descriptions are returned to the caller only — not embedded or indexed.
"""

from app.model_gateway import describe_image as gateway_describe_image

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def describe_image(image_path: str, question: str = None) -> str:
    """
    Sends an image to the active Model Gateway vision model and returns a factual
    description of its content as plain text. If `question` is given,
    that specific question is asked about the image instead of the
    default description prompt.

    Never raises — returns a clear error string on any failure (missing
    file, unsupported format, API error).
    """
    return gateway_describe_image(image_path=image_path, question=question)
