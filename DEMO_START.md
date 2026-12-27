# ARK Demo — Start Commands (Windows / PowerShell)

Verified against the real code and config in this repo on 2026-11-24:
`api/main.py`, `frontend/vite.config.ts`, `frontend/.env`, `frontend/package.json`.

This repo has **two** UIs. The one actually wired to the current backend
(`api/main.py`'s FastAPI routes, `app/agent_communication.py`'s approval
flow, etc.) is the **React frontend** — that is what `README.md` describes
as the current architecture. There is also a legacy `streamlit run
ui/streamlit_app.py` entry point (`main.py`, `SETUP.md`) that talks to the
orchestrator directly, not through `api/main.py`. **Use the React frontend
for the demo** unless you specifically rehearsed the Streamlit path.

## 1. Activate the virtual environment

From the repo root (`C:\Projects\ARK-Agentic-Retrieval-Knowledge-Engine`):

```powershell
venv\Scripts\Activate.ps1
```

If PowerShell blocks script execution, run once (as the current user):
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then retry.

## 2. Start the backend (FastAPI)

In the activated venv, from the repo root:

```powershell
venv\Scripts\python.exe -m uvicorn api.main:app --port 8000
```

- URL: **http://localhost:8000**
- Health check: **http://localhost:8000/health** (also served at `/`)
- Add `--reload` only if you intend to edit backend code live during the
  demo; omit it for a plain, slightly faster boot.

## 3. Start the frontend (React/Vite)

In a second PowerShell window (no venv needed — this is Node, not Python):

```powershell
cd frontend
npm run dev
```

- URL: **http://localhost:5173**
- `frontend/vite.config.ts` pins the dev server to port 5173 on `localhost`.
- `frontend/.env` sets `VITE_API_BASE_URL=http://localhost:8000` — already
  correct for the backend command above; no edit needed.

## 4. Open the demo

Open **http://localhost:5173** in a browser. The frontend calls the backend
at `http://localhost:8000` automatically.

## (Legacy, not the demo path) Streamlit UI

```powershell
venv\Scripts\python.exe main.py
```

Opens **http://localhost:8501**. This talks to the orchestrator directly,
bypassing `api/main.py`'s Agent Runtime/approval wiring entirely — do not
use this for the agentic-approval parts of the demo.
