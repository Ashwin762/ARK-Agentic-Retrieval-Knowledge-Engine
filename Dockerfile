# ARK backend container -- FastAPI (api.main:app) + real MCP filesystem
# server support. MCP Tools/Codebase Analysis spawn the official
# @modelcontextprotocol/server-filesystem package via `npx` (see
# app/mcp_client.py) -- that requires a real Node.js install alongside
# Python, not just Python alone.
#
# Dual-purpose: works as-is on both Hugging Face Spaces (Docker SDK --
# see README.md's frontmatter) and Render (see render.yaml). Confirmed
# against HF's own current Docker Spaces docs
# (huggingface.co/docs/hub/spaces-sdks-docker) for the two things that
# differ from Render: the port convention and the mandatory non-root
# UID 1000 user -- both handled below in a way that doesn't break Render.

FROM python:3.14-slim

# ── System dependencies: Node.js (for npx/MCP server spawning) -- done as
# root, before creating/switching to the non-root user below, since apt
# and global npm installs need root-owned system directories. ───────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
        gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

# ── Pre-install the real MCP filesystem server package at build time,
# not first-request time. `npx -y <pkg>` would otherwise do a real npm
# registry fetch on the first tool call in production -- slower, and a
# real point of failure if the registry is unreachable right when a
# user's first request needs it. Global install (as root, above the user
# switch) is world-readable/executable by default, so the non-root user
# created below can still resolve and run it via npx with no network
# call and no permission issue. ──────────────────────────────────────────
RUN npm install -g @modelcontextprotocol/server-filesystem

# ── Non-root user, required by Hugging Face Spaces (Docker Spaces run as
# UID 1000; see "Permissions" in HF's Docker Spaces docs) and harmless/
# good practice on Render too -- created and switched to BEFORE any app
# COPY or pip install, matching HF's own documented pattern exactly. ────
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH

WORKDIR $HOME/app

# ── Python dependencies (own layer so this only rebuilds when
# requirements*.txt actually change, not on every source edit). --user
# because this now runs as the non-root "user", which can't write to the
# root-owned system site-packages.
#
# requirements-lowmem.txt (fastembed) is installed here too, in every
# image, even though it's only USED when ARK_LOW_MEMORY_MODE is set at
# runtime (see app/embedder.py) -- this one Dockerfile serves both
# platforms, and Render needs the flag on (see render.yaml) while HF
# Spaces doesn't (16GB RAM is ample either way, see DEPLOYMENT.md). Baking
# both dependency sets into one shared image is simpler and safer than
# conditional build args or two Dockerfiles; the extra install cost is
# small and HF Spaces' 50GB disk makes it a non-issue there. ─────────────
COPY --chown=user requirements.txt requirements-lowmem.txt ./
RUN pip install --no-cache-dir --user -r requirements.txt -r requirements-lowmem.txt

# ── Application source ───────────────────────────────────────────────
COPY --chown=user . .

# Real, gitignored, runtime-only directories (vector store, MCP sandbox,
# uploads) get created on demand by the app itself (os.makedirs(...,
# exist_ok=True) throughout) -- nothing to pre-create here. This storage
# is EPHEMERAL on both HF Spaces' default disk and Render's free tier
# (wiped on every restart/redeploy); see DEPLOYMENT.md for what that
# means in practice and each platform's paid persistent-storage option.

# HF Spaces' Docker SDK defaults to port 7860 (see README.md's
# app_port: 7860) and does not inject its own $PORT-style env var the
# way Render does. Render DOES inject a real $PORT at runtime. Shell-form
# CMD with ${PORT:-7860} honors Render's real port when present and
# falls back to exactly 7860 (HF's default) when it isn't -- one
# Dockerfile, correct on both platforms, no conflict. (Exec-form CMD
# would pass ${PORT:-7860} through literally, unexpanded -- shell form
# is required for the substitution to actually happen.)
EXPOSE 7860

CMD uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-7860}
