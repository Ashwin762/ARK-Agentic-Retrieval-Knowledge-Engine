---
title: ARK Agentic Retrieval Knowledge Engine
emoji: 🧠
colorFrom: blue
colorTo: purple
sdk: docker
app_port: 7860
---

# ARK — Agentic Retrieval & Knowledge Engine

ARK combines hybrid document retrieval, a permission-gated Agent Runtime,
live web search, codebase analysis, and a knowledge graph into one
backend, exposed over a FastAPI HTTP API (`api/main.py`) and a React
frontend (`frontend/`).

This Space runs the backend via the Docker SDK (see the frontmatter
above and `Dockerfile`). For local development, full setup instructions,
and configuration reference, see:

- [`SETUP.md`](./SETUP.md) — local dev setup
- [`DEPLOYMENT.md`](./DEPLOYMENT.md) — deploying this Space (or to
  Render, via `render.yaml`) for real, including required secrets and
  known limitations (ephemeral storage on both platforms' free/default
  tiers)

## Required secrets

This Space needs the following set as **Repository secrets** (Settings →
Variables and secrets), never committed to this repo — see
`DEPLOYMENT.md` for the full list and why.
