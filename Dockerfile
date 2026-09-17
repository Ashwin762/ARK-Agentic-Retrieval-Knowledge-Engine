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

# ── Where model caches live, explicit and fixed -- set BEFORE the
# pre-caching step below so the exact same paths get written at build
# time and read at runtime (verified against each library's own real
# cache-resolution logic, not assumed):
#   - HF_HOME: huggingface_hub's own real default cache root (confirmed
#     via huggingface_hub.constants.HF_HOME in this exact pinned version)
#     -- both `sentence-transformers` (torch mode) and `transformers`
#     resolve their downloads through huggingface_hub, so setting this
#     one var covers both, with no separate SENTENCE_TRANSFORMERS_HOME
#     needed (confirmed absent from this pinned sentence-transformers
#     version's own source -- it doesn't define one anymore).
#   - FASTEMBED_CACHE_PATH: fastembed does NOT read HF_HOME at all --
#     confirmed from fastembed/common/utils.py's define_cache_dir(): with
#     no explicit cache_dir passed (app/embedder.py passes none), it
#     defaults to <tempdir>/fastembed_cache unless this env var is set.
#     Left as the tempdir default, this would NOT reliably survive into
#     the built image layer, so it's pinned to a real, stable path here.
ENV HF_HOME=$HOME/.cache/huggingface \
    FASTEMBED_CACHE_PATH=$HOME/.cache/fastembed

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

# ── Pre-bake BOTH real embedding models into the image at build time,
# same principle as the MCP filesystem server pre-install above: a cold
# boot on Render's/Spaces' ephemeral disk must never need to reach
# huggingface.co, which was previously a real risk (unauthenticated HF
# Hub requests, real rate limits, and every free-tier sleep/wake cycle
# would re-trigger it). Runs in its own layer, after deps but before the
# app source COPY, so it only rebuilds if the model/deps actually change.
# Downloads the SAME model both embedding paths actually use at runtime
# (sentence-transformers/all-MiniLM-L6-v2) -- torch mode via
# SentenceTransformer, low-memory mode via fastembed's ONNX build of the
# same model (fastembed resolves this to its own qdrant/
# all-MiniLM-L6-v2-onnx mirror internally -- real, confirmed behavior,
# not assumed). Both must succeed at build time for the build itself to
# succeed -- a build-time failure here is far better than discovering a
# missing model at a real user's cold boot. ──────────────────────────────
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')" \
    && python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='sentence-transformers/all-MiniLM-L6-v2')"

# ── Force cache-only at runtime, no exceptions. Both huggingface_hub
# (torch/sentence-transformers path) and fastembed itself (confirmed:
# fastembed/common/model_management.py checks this exact env var and
# forces local_files_only=True when set) treat this as a hard "never hit
# the network" signal. Set AFTER the pre-caching step above so the BUILD
# still has real network access to actually populate the cache -- only
# the running container is locked to cache-only. If the two models above
# were somehow missing or mismatched, this makes the container fail loud
# at boot instead of silently, slowly falling back to a live download
# (same fail-loud philosophy as the ARK_DEPLOYMENT_MODE token gate in
# api/main.py). Real proof this works: see DEPLOYMENT.md's offline-mode
# verification. ──────────────────────────────────────────────────────────
ENV HF_HUB_OFFLINE=1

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
