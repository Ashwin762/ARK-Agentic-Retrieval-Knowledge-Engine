import subprocess
import sys
import os

def main():
    """Launch ARK's Streamlit UI"""
    print("🧠 Starting ARK — Agentic Retrieval & Knowledge Engine...")
    print("Opening browser at http://localhost:8501")
    
    subprocess.run([
        sys.executable, "-m", "streamlit", "run",
        "ui/streamlit_app.py",
        "--server.port", "8501",
        "--browser.gatherUsageStats", "false"
    ])

if __name__ == "__main__":
    main()