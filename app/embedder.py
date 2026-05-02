from sentence_transformers import SentenceTransformer
import numpy as np

# Load the embedding model once
# This model runs locally — no API needed
model = SentenceTransformer('all-MiniLM-L6-v2')

def embed_text(text: str) -> np.ndarray:
    """Convert a single text string into an embedding vector"""
    return model.encode(text, convert_to_numpy=True)

def embed_texts(texts: list) -> np.ndarray:
    """Convert a list of text strings into embedding vectors"""
    return model.encode(texts, convert_to_numpy=True, show_progress_bar=True)