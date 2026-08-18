"""
Codebase analysis — combines the real MCP filesystem client with an LLM
call to demonstrate ARK's same retrieve-then-verify engine working in a
second domain (code) instead of documents.

Reuses mcp_client.py's existing connect/list/call functions as-is; this
module only adds an orchestration layer on top of them. Not wired into
doc_mode.py's planner/evaluator/reflection machinery — a simpler, direct
demonstration for now, same LLM/connection pattern, different domain.
"""

import os

from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, SystemMessage
from dotenv import load_dotenv

from app.mcp_client import call_tool, connect_filesystem_server, close_connection

load_dotenv()

MAX_FILES_TO_ANALYZE = 10
MAX_FILE_CHARS = 4000    # guard against one huge file blowing up the prompt
MAX_TOTAL_CHARS = 20000  # guard against many small files adding up past the model's TPM limit

# Same ChatGroq instantiation pattern used in doc_mode.py / knowledge_graph.py
llm = ChatGroq(
    api_key=os.getenv("GROQ_API_KEY"),
    model_name="openai/gpt-oss-120b",
    temperature=0.2
)


async def analyze_codebase(session, target_dir: str, focus: str) -> str:
    """
    Lists `target_dir` via the connected filesystem MCP session, reads up
    to MAX_FILES_TO_ANALYZE .py files from it, and asks the LLM to analyze
    the collected source according to `focus`.

    Never raises — returns a clear "Error: ..." string on any failure
    (listing failure, no .py files found, unreadable file, LLM error).
    """
    try:
        listing_result = await call_tool(session, "list_directory", {"path": target_dir})
        if not listing_result["success"]:
            return f"Error: failed to list '{target_dir}' — {listing_result['error']}"

        py_filenames = [
            line.replace("[FILE]", "", 1).strip()
            for line in listing_result["text"].splitlines()
            if line.startswith("[FILE]") and line.strip().endswith(".py")
        ]

        if not py_filenames:
            return f"No .py files found in '{target_dir}'."

        py_filenames = py_filenames[:MAX_FILES_TO_ANALYZE]

        collected = []
        total_chars = 0
        files_read = 0
        for filename in py_filenames:
            if total_chars >= MAX_TOTAL_CHARS:
                collected.append(f"--- (remaining files skipped — total size budget reached) ---")
                break

            file_path = os.path.join(target_dir, filename)
            read_result = await call_tool(session, "read_text_file", {"path": file_path})
            if not read_result["success"]:
                collected.append(f"--- {filename} ---\n[Could not read: {read_result['error']}]")
                continue

            remaining_budget = MAX_TOTAL_CHARS - total_chars
            content = read_result["text"][:min(MAX_FILE_CHARS, remaining_budget)]
            collected.append(f"--- {filename} ---\n{content}")
            total_chars += len(content)
            files_read += 1

        source_bundle = "\n\n".join(collected)

        system_prompt = (
            "You are ARK — a precise code analysis assistant. Analyze the "
            "provided source files factually and specifically, citing file "
            "names where relevant. Base your analysis strictly on the code shown."
        )
        user_prompt = f"""Analysis focus: {focus}

Source files from '{target_dir}' ({files_read} file(s)):

{source_bundle}

Provide a clear, specific analysis based strictly on the code above."""

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ]
        response = llm.invoke(messages)
        return response.content.strip() if response.content else "The model returned an empty response."

    except Exception as e:
        return f"Error: codebase analysis failed — {type(e).__name__}: {e}"


async def run_codebase_analysis(target_dir: str, focus: str) -> dict:
    """
    End-to-end demo used by the UI: connects fresh to the filesystem MCP
    server scoped to target_dir (same connect/close pattern as
    mcp_client.run_filesystem_demo), runs analyze_codebase() over it, and
    disconnects.

    Streamlit reruns the whole script on every interaction, and
    asyncio.run() tears its event loop down when it returns — so a live
    MCP session from an earlier button click can't safely be reused here.
    Connecting fresh per click keeps this correct and matches how
    "Connect & List Files" already works.

    Always returns a dict with "success" plus either "analysis" or a
    clear "error" — never raises.
    """
    if not os.path.isdir(target_dir):
        return {"success": False, "error": f"'{target_dir}' does not exist or is not a directory."}

    connection = await connect_filesystem_server(target_dir)
    if not connection["success"]:
        return {"success": False, "error": connection["error"]}

    try:
        analysis = await analyze_codebase(connection["session"], target_dir, focus)
        if analysis.startswith("Error:"):
            return {"success": False, "error": analysis}
        return {"success": True, "analysis": analysis}
    finally:
        await close_connection(connection)
