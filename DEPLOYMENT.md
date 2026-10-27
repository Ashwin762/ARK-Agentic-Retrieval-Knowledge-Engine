# Deploying ARK

Backend on **[Hugging Face Spaces](https://huggingface.co/spaces)** (Docker
SDK) — see below for why this replaced Render as the primary path — with
**[Render](https://render.com)** kept as a documented alternative using the
same `Dockerfile`. Frontend on [Vercel](https://vercel.com) (Netlify works
identically — see the note at the bottom). This document describes what's
been **prepared**; nothing has been deployed yet. Review everything here
before pushing anything live for real.

## Read this first: which platform's free/default tier is actually viable?

**Real, rigorously measured memory usage**, default mode (RSS via `psutil`,
cross-checked three independent ways — a manual step-by-step import walk, a
direct `import api.main`, and an actual `uvicorn api.main:app` subprocess
measured externally after a real `/health` boot and a real `/api/v1/chat`
request — all three agreed within ~20MB of each other): **~570–590MB idle**,
**~650–700MB under real query load** (a document processed, hybrid retrieve
+ cross-encoder rerank actually exercised). An earlier claim in this file of
"~4.1GB RAM" could **not** be reproduced under rigorous measurement in this
environment and was corrected once (see git history) — it remains
unreproducible and should be treated as stale.

**`ARK_LOW_MEMORY_MODE` (see the section below) genuinely helps, but doesn't
fully solve it.** Re-triangulated the same three ways with the flag set:
**~428–436MB idle** (clears Render's 512MB cap with ~76–84MB real margin) —
but **~606MB under real load** (embedding + querying a real 200-chunk
document), which does **not** clear the cap. The gap between the idle win
and the load result traces to a genuinely separate, structural cost
discovered during this measurement: `langchain_core`'s `BaseChatModel`
(needed for `app/model_gateway.py`'s Groq/Ollama LLM routing, in *every*
mode, nothing to do with embeddings) transitively imports `torch` on its
own, costing **~226MB**, regardless of which embedding engine is active.
The low-memory embedder swap (~280MB idle / ~190MB loaded savings, see
below) is real and working correctly — it just isn't the whole story, and
this second torch import wasn't visible until this full re-measurement.
Eliminating it would mean restructuring `model_gateway.py`'s LLM abstraction
away from `langchain_core.BaseChatModel` — a real, separate, more invasive
change, out of scope for this pass.

**Hugging Face Spaces (CPU Basic): yes, comfortably, regardless of any of
the above.** Confirmed via HF's own current docs
(huggingface.co/docs/hub/spaces-overview): CPU Basic gives **2 vCPU, 16GB
RAM, 50GB disk**, at no hourly cost — even the worst-case ~700MB default-mode
loaded footprint uses well under 5% of that. `ARK_LOW_MEMORY_MODE` is left
**unset** on Spaces (see `README.md`) since there's no reason to trade
embedding quality/speed for memory headroom that already exists.

**One real caveat, also confirmed from HF's current docs, not to be
skipped:** creating a Space that *runs on compute* (Docker or Gradio SDK)
currently requires a paid HF plan (PRO for a personal account, Team/Enterprise
for an org) — the CPU Basic *hardware* itself is billed at $0/hour, but the
ability to create a Docker Space at all is gated behind that plan. Static
Spaces are free for everyone; this one isn't static. Confirm current pricing
at huggingface.co/pricing before assuming otherwise — this is the kind of
detail platforms change without much notice.

**Render's free web service tier: real, non-trivial OOM risk remains, even
with `ARK_LOW_MEMORY_MODE` on (it is on by default in `render.yaml`).** Idle
boot should succeed with real margin (~430MB vs. 512MB). Processing a real
document under real use measured ~606MB — over the cap — so an OOM kill
during actual document processing is a real possibility on the free plan,
not a resolved problem. Render's tier limits can change, so verify current
numbers on Render's own pricing page before assuming otherwise. The
`render.yaml` in this repo is still configured for `plan: free` because
that's what was originally asked for — upgrading the plan (or eliminating
the `langchain_core.BaseChatModel` torch cost above) are the two real paths
to actually clearing 512MB under load; neither is done here.

Given this, **Hugging Face Spaces remains the primary, recommended path**
below (real memory usage isn't in question there); Render is kept as a
documented alternative (same `Dockerfile`, no conflict — see "Why both
`render.yaml` and Spaces?" below) that's meaningfully better than before
this work, but not a clean guarantee under real load on the free plan.

## Backend: Hugging Face Spaces (Docker SDK) — primary path

### What's prepared
- **`Dockerfile`** — Python 3.14 + a real Node.js install (MCP Tools /
  Codebase Analysis spawn `@modelcontextprotocol/server-filesystem` via
  `npx` — see `app/mcp_client.py` — this needs a genuine Node runtime
  alongside Python). The MCP filesystem server package is pre-installed at
  build time so the first real tool call in production doesn't have to do a
  live npm registry fetch. Both embedding models (torch and fastembed/ONNX)
  are pre-baked into the image the same way — see "Cold-boot model
  pre-baking" below. Runs as a non-root user (`useradd -m -u 1000
  user` → `USER user`, before any `COPY`/install), matching HF Spaces'
  documented requirement that Docker Spaces run as UID 1000. Starts
  `uvicorn api.main:app` bound to `0.0.0.0:7860` — HF Spaces' Docker SDK
  default port, confirmed live against HF's current docs
  (huggingface.co/docs/hub/spaces-sdks-docker) rather than assumed.
- **`README.md`** frontmatter — the YAML block HF Spaces reads to recognize
  this repo as a Docker-SDK Space:
  ```yaml
  ---
  title: ARK Agentic Retrieval Knowledge Engine
  emoji: 🧠
  colorFrom: blue
  colorTo: purple
  sdk: docker
  app_port: 7860
  ---
  ```
  `sdk: docker` and `app_port: 7860` are the two fields that matter
  functionally; `title`/`emoji`/`colorFrom`/`colorTo` only affect how the
  Space is displayed.
- **`.dockerignore`** — keeps the build context lean (no `venv/`,
  `frontend/`, test files, or gitignored runtime data baked into the image).

### Environment variables (set as HF "Repository secrets")

Same variables as the Render path below, but HF's mechanism for setting them
is different: Space **Settings → Variables and secrets → New secret**. Values
entered there are injected as real environment variables at container
runtime and are **never committed to any file in this repo** — same
principle as Render's dashboard-only token, just HF's own UI for it. Secrets
are private (unlike public "Variables") and can't be read back once set.

| Variable | Required? | What it is |
|---|---|---|
| `GROQ_API_KEY` | Yes | Free key from console.groq.com/keys |
| `SERPER_API_KEY` | Yes (for web_search) | Free key from serper.dev/api-key |
| `JINA_API_KEY` | Yes, if `ARK_EMBEDDING_PROVIDER=jina` below | Free key from jina.ai (confirmed hands-on: no credit card needed) — see `app/embedding_gateway.py`. Read only from this environment variable, same as `GROQ_API_KEY`/`SERPER_API_KEY` above; never hardcoded in `Dockerfile`, `render.yaml`, or any committed file. |
| `ARK_EMBEDDING_PROVIDER` | Recommended: `jina` | Which embedding provider `app/retriever.py`/`app/multi_doc_store.py` use. `jina`: the hosted API (needs `JINA_API_KEY` above) — avoids loading local sentence-transformers/torch, which this plan's memory cap can't comfortably absorb on top of everything else already running. Unset/`local`: the existing local embedder (fine for dev, heavy here). Not a secret — a plain **Variable** is correct. |
| `ARK_DEPLOYMENT_MODE` | Set to `public` | Makes `ARK_AGENT_TOKEN` mandatory at boot — see `api/main.py`. Without this, the server would start even with no token, which is fine locally but wrong for a real public deployment. Can be set as a plain **Variable** (not secret) since it isn't sensitive, or as a secret — either works. |
| `ARK_AGENT_TOKEN` | Yes, because of the line above | **A real value has been generated for this deployment — see below.** Enter it as a Space secret; it is deliberately not written into `README.md`, `Dockerfile`, or any other committed file. |
| `ARK_CORS_ALLOWED_ORIGINS` | Yes, once the frontend is deployed | Your real deployed frontend origin (e.g. `https://ark.vercel.app`), comma-separated if more than one. Without this, the browser's CORS preflight will fail and the deployed frontend won't be able to reach the deployed backend at all. |
| `ARK_ALLOW_FULL_DISK_ACCESS` | **Do not set** | Deliberately absent from every file in this repo. Leaving it unset means `read_unrestricted_file` (system-wide filesystem read, the highest-risk tool in ARK's Agent Runtime) never even registers — see `app/tool_registry.py`. Do not add this as a Space variable/secret unless that's a deliberate, separate decision. |

**Your real `ARK_AGENT_TOKEN`** (freshly generated for this deployment,
`secrets.token_urlsafe(32)` — the same value already generated for the
Render path; use the same one regardless of which platform you actually
deploy to):

```
_w1m79IPwqiCJTklaJpcd5AGdQ6mP_suC-pW1PU8P5A
```

Treat this as a real secret: don't paste it into a public channel, commit
it, or reuse it elsewhere. Rotate it (generate a new one, same command) if
it's ever exposed.

### Deploying (once you're ready — not done yet)
1. On huggingface.co: **New → Space**. Choose a name, visibility, and
   **SDK: Docker**. Under hardware, explicitly select **CPU Basic** (the
   free tier confirmed viable above) — don't leave it on whatever HF
   defaults to without checking.
2. Push this repo's contents (including `Dockerfile`, `.dockerignore`,
   `README.md`) to the Space's git repo, same as pushing to any git remote
   — HF Spaces rebuilds automatically on every push.
3. Before (or right after) the first build finishes: Space **Settings →
   Variables and secrets** → add `GROQ_API_KEY`, `SERPER_API_KEY`,
   `JINA_API_KEY` (if using `ARK_EMBEDDING_PROVIDER=jina`),
   `ARK_DEPLOYMENT_MODE=public`, `ARK_AGENT_TOKEN` (the value above), and
   `ARK_CORS_ALLOWED_ORIGINS` (once you know the frontend's URL — you can
   deploy the backend first with this temporarily unset/wrong and fix it
   after the frontend is up).
4. Watch the real build logs on the Space page for the first build/boot —
   confirm it actually starts (`ARK_DEPLOYMENT_MODE=public` with no token
   would fail loud at boot by design; see `api/main.py`).
5. Your backend's real URL will be `https://<your-username>-<space-name>.hf.space`
   (confirmed format from HF's own docs) — this is what you'll set as
   `VITE_API_BASE_URL` for the frontend, below.

### Ephemeral storage on Spaces — a real, accepted limitation, not a bug

Confirmed from HF's current docs (huggingface.co/docs/hub/spaces-storage):
*"This disk space is ephemeral, meaning its content will be lost if your
Space restarts or is stopped."* Same practical consequence as Render's
ephemeral disk, described in full below — `vector_store/`, `mcp_sandbox/`,
`uploads/`, and any processed document library are gone on every rebuild,
restart, or (on free hardware) the automatic sleep-after-inactivity HF
applies to unused Spaces.

If you need documents to survive restarts on Spaces specifically, HF's
paid, real answer is a **Storage Bucket**: an attachable persistent volume,
mounted into the container at a path you choose, configurable from the
Space settings UI or the `huggingface_hub` Python API. See
huggingface.co/docs/hub/spaces-storage and -storage-buckets for current
pricing and setup — genuinely out of scope for this deployment prep, same
as Render's persistent-disk upgrade below.

## Why both `render.yaml` and a Spaces-ready `README.md`/`Dockerfile`?

Not stale, not conflicting — a deliberate choice. The `Dockerfile`'s
`CMD` uses `${PORT:-7860}` (shell form, so the substitution actually
happens): it honors Render's real injected `$PORT` env var when present,
and falls back to exactly `7860` — HF Spaces' `app_port` — when it isn't.
One `Dockerfile` is genuinely correct on both platforms with no edits
required either way, so there's nothing stale to flag: `render.yaml`
still works exactly as before and is kept as a real alternative path, not a
leftover. If you only ever intend to use Spaces, `render.yaml` is inert and
harmless to leave in place; delete it yourself if you'd rather not carry it.

## `ARK_LOW_MEMORY_MODE`

An opt-in flag (`app/embedder.py`, `app/retriever.py`,
`app/knowledge_graph.py`, `app/graph_store.py`) that trades some embedding
speed and quality for real, measured memory savings. **Unset by default —
local dev and the full test suite never need it** (395 passed / 34 skipped
with the flag unset — 390 pre-existing plus 5 new real tests for the
document-size cap below, byte-for-byte identical pass count for everything
that existed before this work). Pre-set to `"1"` in `render.yaml` for the
Render path; left unset for HF Spaces.

What it actually changes when set:
- **Embedder**: swaps `sentence-transformers`/torch for `fastembed`'s ONNX
  Runtime backend, running the *same* model
  (`sentence-transformers/all-MiniLM-L6-v2`) so the embedding space itself
  doesn't change — only the runtime engine. Tuned settings
  (`arena_extend_strategy="kSameAsRequested"`, `threads=2`, `batch_size=32`)
  matter: the untuned defaults measured *worse* peak memory than torch, not
  better, during this work — see git history for that measurement.
- **Reranker**: degrades to RRF-only (skips the cross-encoder model
  entirely — real, verified: `retriever.cross_encoder` stays `None`
  throughout a real query/rerank cycle in this mode). The cross-encoder's
  own cost is small (~11–50MB); the real win is simply never importing
  `sentence_transformers`/torch a second time for it.
- **Knowledge graph** (`networkx`/`matplotlib`, in `knowledge_graph.py` and
  `graph_store.py`): imports moved from module level into the specific
  functions that use them, so they only load on an actual first graph call.
  This one is **unconditional** — active in both modes, since it's a pure
  import-timing change with no functional tradeoff.

**Real measured impact** (see "Read this first" above for the full-app
numbers): the embedder swap alone measured ~493MB→~213MB idle,
~584MB→~394MB after embedding a real 200-chunk document, in isolation.
Combined with the reranker/graph changes in the *full* app, idle drops from
~571MB to ~428–436MB. Under real load, the full-app number is ~606MB — real
savings (~650–700MB → ~606MB), but not enough alone to clear Render's
512MB, for the structural `langchain_core.BaseChatModel` reason explained
above.

**Real throughput cost, not glossed over:** embedding the same real
200-chunk document took **5.5s by default vs. 15.8s in low-memory mode**
(~2.8x slower — 36.1 vs 12.7 chunks/sec, measured directly). For ARK's
one-document-at-a-time request pattern this is likely acceptable (real LLM
calls elsewhere already take longer), but it's a real, non-negligible
tradeoff, not a free lunch.

Requires `requirements-lowmem.txt` (`fastembed`) — installed in every
Docker image (both platforms share one Dockerfile) regardless of whether
the flag is set, so switching it on/off is purely a runtime env var change,
never a rebuild. Not part of `requirements.txt` itself, so local dev never
needs to install it unless the flag is explicitly set locally too.

### Document-size safety cap (`LOW_MEMORY_MAX_CHUNKS = 10`)

`ARK_LOW_MEMORY_MODE` alone reduces memory usage but doesn't cap it — a
large enough document could still push real usage over Render's 512MB
limit. `app/embedder.py`'s `LOW_MEMORY_MAX_CHUNKS` (currently **10**),
enforced in both `app/doc_mode.py`'s `process_document()` (the single-
document path) and `app/multi_doc_store.py`'s `process_document_indexed()`
(the multi-document path `discover_and_answer` uses), makes the risky
memory range **structurally unreachable** rather than just unlikely: a
document that would produce more than 10 real chunks is rejected outright,
with a clear message (`"This document has N chunks, which exceeds the
10-chunk limit for this deployment's low-memory mode..."`), not truncated
silently and not left to risk an OOM kill.

**Why 10, and not a bigger, more generous number — the real, non-obvious
finding this is based on:** a single document's first-call peak isn't
actually the number that matters. Real measurement showed ONNX Runtime's
memory arena does **not** shrink back down between separate document-
processing calls in the same long-running server process — exactly the
real deployed scenario, where one process handles many users' uploads
over its lifetime, not one document then a restart. A 20-chunk document
processed once peaked at a seemingly-safe ~494.5MB, but processing a
*second* 20-chunk document in the same process pushed steady-state RSS to
~539MB — over the 512MB cap — and it stayed there for every call after
that (a genuine plateau, not a slow leak: three consecutive rounds of a
five-round repeated-upload test were identical to the decimal MB). The
same plateau showed up identically whether it was one document
reprocessed repeatedly, or several different documents processed in one
`discover_and_answer` multi-file call — so one per-document cap, applied
consistently in both code paths, is sufficient; no separate running-total
cap across documents was needed (verified: 5 separate documents at the
chosen cap size plateaued at ~484MB, matching 5 repeated calls on a single
document at the same size).

Real steady-state data (2nd call onward — the number that actually
matters for a real deployment, not the misleadingly-lower first-call
number):

| Chunks/doc | Steady-state RSS | Real margin under 512MB |
|---|---:|---:|
| 10 | ~483–484MB | ~28MB |
| 12 | ~478MB | ~34MB |
| 15 | ~527MB | **over the cap** |
| 20 | ~539MB | **over the cap** |

10 was chosen for real, verified margin at steady state — not just on the
first call — consistent across both the single- and multi-document paths.
A real test document at 500 words/chunk × 10 chunks caps out around 4,300
words (~8-9 pages); larger documents need a deployment without
`ARK_LOW_MEMORY_MODE` set (e.g. Hugging Face Spaces).

## Cold-boot model pre-baking

Both real embedding models — `sentence-transformers/all-MiniLM-L6-v2` for
the default (torch) path, and its fastembed/ONNX equivalent for
`ARK_LOW_MEMORY_MODE` — are downloaded and cached into the Docker image
itself at **build** time, not left to download on first use. Same
principle as the MCP filesystem server pre-install above, and it closes a
real gap: without this, Render's/Spaces' ephemeral disk meant every cold
boot (which on Render's free tier means every wake-from-sleep, not a rare
event) would re-fetch from Hugging Face Hub — slower, and every request so
far in this work logged "sending unauthenticated requests to the HF Hub",
meaning lower rate limits and a real risk of a failed boot if HF Hub was
slow or rate-limited at exactly the wrong moment.

**Exact cache paths, confirmed from each library's own source, not
assumed:**
- `HF_HOME=$HOME/.cache/huggingface` — `huggingface_hub`'s real default
  cache root (confirmed via `huggingface_hub.constants.HF_HOME` in the
  exact pinned version this project uses). Both `sentence-transformers`
  and `transformers` resolve their downloads through `huggingface_hub`, so
  this one variable covers the default/torch path — there's no separate
  `SENTENCE_TRANSFORMERS_HOME` to also set; confirmed absent from this
  pinned `sentence-transformers` version's own source.
- `FASTEMBED_CACHE_PATH=$HOME/.cache/fastembed` — fastembed does **not**
  read `HF_HOME` at all (confirmed from `fastembed/common/utils.py`'s
  `define_cache_dir()`): left unset, it defaults to
  `<tempdir>/fastembed_cache`, which would not reliably survive into a
  built image layer. This variable is fastembed's own real override.

Both variables are set in the Dockerfile *before* the pre-caching `RUN`
step, so build time and runtime read from the identical path — verified
directly, not just declared: real local runs (`HF_HOME`/
`FASTEMBED_CACHE_PATH` pointed at fresh, empty directories, matching a
brand-new image) confirm the real on-disk layout each library actually
writes:
```
$HF_HOME/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/.../model.safetensors
$FASTEMBED_CACHE_PATH/models--qdrant--all-MiniLM-L6-v2-onnx/snapshots/.../model.onnx
```
(fastembed resolves the same logical model name to its own
`qdrant/all-MiniLM-L6-v2-onnx` mirror internally — real, confirmed
behavior from an actual run, not assumed.)

**Real measured size added to the image:** 88MB (torch/HF cache) + 87MB
(fastembed/ONNX cache) = **~175MB total**. (Measured as real on-disk bytes
from an actual local run with Docker Desktop unavailable in this
environment to get a literal `docker images` diff — this is the dominant
contributor to any image-size increase either way, but treat it as a
real, close estimate rather than a `docker build`-confirmed number.
Expect a build time increase too: both models now download during the
image build instead of never (dev) or at first request (previously).)

**`HF_HUB_OFFLINE=1` is set permanently at runtime** (after the
pre-caching step, so the build itself still has real network access) —
both `huggingface_hub` and fastembed itself (confirmed: fastembed's own
`model_management.py` explicitly checks this exact variable and forces
`local_files_only=True`) treat it as a hard "never touch the network"
signal. This is a deliberate fail-loud choice: if the pre-baked cache were
ever missing or mismatched, the container fails at boot instead of
silently, slowly falling back to a live download — same philosophy as
`ARK_DEPLOYMENT_MODE`'s boot-time token gate in `api/main.py`.

**Real proof this actually works, not just that the download happened
once during build:** ran the real production `import api.main` chain plus
a real `embed_text()` call, in a fresh process, with `HF_HUB_OFFLINE=1`
and the cache paths above pointed at the pre-populated cache from the
build-time step — **and with outbound network sockets actively blocked**
(`socket.socket.connect`/`connect_ex` monkeypatched to raise immediately
on any attempted connection, not just trusting that `HF_HUB_OFFLINE`'s own
internal check would short-circuit first). Both modes passed:
```
=== DEFAULT (torch/sentence-transformers): PASSED -- boots and embeds using ONLY the pre-baked cache, zero network ===
=== LOW_MEMORY (fastembed/ONNX): PASSED -- boots and embeds using ONLY the pre-baked cache, zero network ===
```
Real embeddings came back in both modes (`shape=(384,)`, non-zero) — the
app genuinely never touches the network for either model at runtime.

## Backend: Render (Docker) — alternative path

### What's prepared
- Same `Dockerfile` and `.dockerignore` as above — no Render-specific
  changes needed.
- **`render.yaml`** — a Render Blueprint: Docker build from this repo,
  free plan, `/health` as the health check path, `ARK_LOW_MEMORY_MODE=1`
  pre-set (see above), and the required env vars (see below).

### Environment variables

Same variables as the Spaces table above, plus `ARK_LOW_MEMORY_MODE`;
Render's mechanism is its own dashboard rather than HF's Repository secrets
UI.

| Variable | Required? | What it is |
|---|---|---|
| `GROQ_API_KEY` | Yes | Free key from console.groq.com/keys |
| `SERPER_API_KEY` | Yes (for web_search) | Free key from serper.dev/api-key |
| `JINA_API_KEY` | Yes, because `ARK_EMBEDDING_PROVIDER=jina` below | Free key from jina.ai (confirmed hands-on: no credit card needed). Already declared `sync: false` in `render.yaml`, same convention as `GROQ_API_KEY`/`SERPER_API_KEY` — Render prompts for the real value in its dashboard; it is never written into `render.yaml`, the `Dockerfile`, or any other committed file. |
| `ARK_EMBEDDING_PROVIDER` | Already set to `jina` in `render.yaml` | Not a secret — a plain `value:`, same as `ARK_LOW_MEMORY_MODE` below. `jina` avoids loading local sentence-transformers/torch on top of everything else already needed to clear this plan's memory cap — see `app/embedding_gateway.py`. |
| `ARK_DEPLOYMENT_MODE` | Set to `public` | Same boot-time gate as above. |
| `ARK_AGENT_TOKEN` | Yes, because of the line above | The same real generated value shown above. Paste it into Render's dashboard directly; it is deliberately NOT written into `render.yaml` (see why below). |
| `ARK_CORS_ALLOWED_ORIGINS` | Yes, once the frontend is deployed | Same as above. |
| `ARK_LOW_MEMORY_MODE` | Already set to `1` in `render.yaml` | Not a secret — a plain `value:`, not `sync: false`. See the section above for what it does and its real, measured limits. Unset it (or override in the dashboard) if you've upgraded off the free plan and would rather have full embedding quality/speed. |
| `ARK_ALLOW_FULL_DISK_ACCESS` | **Do not set** | Same as above — deliberately absent from `render.yaml` and every env file in this repo. |

Paste the same `ARK_AGENT_TOKEN` value from above into Render's dashboard as
the `ARK_AGENT_TOKEN` value when you create the service (Environment tab).
It is intentionally **not** written into `render.yaml` — that file gets
committed to source control, and a real bearer token committed to git is a
real bearer token leaked to anyone with repo read access, forever, in git
history. `render.yaml` marks it `sync: false`, Render's own convention for
"ask me for this in the dashboard, never store it in the blueprint."

### Deploying (once you're ready — not done yet)
1. Push this repo (including `Dockerfile`, `.dockerignore`, `render.yaml`)
   to GitHub/GitLab.
2. In Render: New → Blueprint → point it at the repo. Render reads
   `render.yaml` and proposes the service.
3. Before the first deploy, fill in the `sync: false` env vars in the
   dashboard: `GROQ_API_KEY`, `SERPER_API_KEY`, `JINA_API_KEY`,
   `ARK_AGENT_TOKEN` (the value above), and `ARK_CORS_ALLOWED_ORIGINS`
   (once you know the frontend's URL — you can deploy the backend first
   with this temporarily unset/wrong and fix it after the frontend is up).
4. Watch the real build logs and real memory usage on the first deploy —
   `ARK_LOW_MEMORY_MODE=1` is already on (see `render.yaml`), so idle boot
   should clear 512MB with real margin, but an OOM kill is still a real
   possibility once a document actually gets processed (see the resource-
   tier note above) unless you've upgraded off the free plan.

*(If you'd rather not use the Blueprint flow: New → Web Service → connect
the repo → Environment: Docker → same env vars as above → health check path
`/health`. Manually reproduces exactly what `render.yaml` declares.)*

### Ephemeral storage on Render — same shape as Spaces, above

Render's free tier (and most PaaS free/low tiers generally) gives your
service a **writable but ephemeral** filesystem: `vector_store/`,
`mcp_sandbox/`, `uploads/`, and anything else ARK writes at runtime persist
only until the instance restarts, redeploys, or spins down after
inactivity. When that happens, all of it is gone — every document you've
processed needs reprocessing, same practical consequence described for
Spaces above. Not a bug in ARK; the real fix is a paid persistent disk (or
an external object store like S3), genuinely out of scope for this
deployment prep.

## Frontend: Vercel (or Netlify — see note below)

### What needs to change
Nothing in the frontend's code. `frontend/src/services/api.ts` already reads
the backend URL from a build-time env var, not a hardcoded value:

```ts
const API_BASE_URL = (import.meta as any).env?.VITE_API_BASE_URL || 'http://localhost:8000';
```

This is Vite's standard `import.meta.env.VITE_*` convention — already
correctly wired, nothing to fix. The only thing to do is **set
`VITE_API_BASE_URL` at build time** to whichever backend you actually
deploy — the Spaces URL (`https://<your-username>-<space-name>.hf.space`)
or the Render URL (`https://ark-backend.onrender.com`-style) — instead of
relying on the `localhost:8000` fallback.

`frontend/.env.production.example` documents this explicitly, mirroring the
existing `.env.example` pattern:

```
VITE_API_BASE_URL=https://your-backend-url.onrender.com
```

(Replace with your real Spaces or Render URL, whichever you use.)

### Deploying on Vercel (once you're ready — not done yet)
1. Import the repo in Vercel, set the project root to `frontend/`.
2. Framework preset: Vite (auto-detected). Build command `npm run build`,
   output directory `dist` (Vercel's Vite defaults — no `vercel.json`
   needed; this app has no client-side router, so there's no SPA-fallback
   rewrite rule to configure either).
3. Project Settings → Environment Variables → add `VITE_API_BASE_URL` set
   to your real deployed backend URL (Spaces or Render) from above. Must be
   set at **build** time (Vite bakes `VITE_*` vars into the built JS
   bundle — it's not something you can change at runtime without
   rebuilding).
4. Once deployed, take the frontend's real Vercel URL and set it as
   `ARK_CORS_ALLOWED_ORIGINS` on the backend (HF Space secret, or Render
   dashboard — whichever you used), then rebuild/redeploy the backend so
   CORS actually allows it.

**Netlify equivalent**: same `VITE_API_BASE_URL` env var, set under
Site settings → Environment variables, with build command `npm run build`
and publish directory `frontend/dist`. Either host works identically here —
Vercel was chosen as the primary instructions only because it's the more
common default for a Vite+React app; there's no ARK-specific reason to
prefer one over the other.

## Summary checklist before actually deploying
- [ ] Decided which backend platform to actually use — Hugging Face Spaces
      (recommended: CPU Basic's 16GB RAM comfortably covers real measured
      usage in either mode, confirm the paid-plan-to-create-a-Docker-Space
      caveat still applies before committing) or Render (confirm you've
      actually upgraded off the free plan, or accept the real OOM risk
      under load documented above even with `ARK_LOW_MEMORY_MODE` on).
- [ ] `GROQ_API_KEY` / `SERPER_API_KEY` set (HF Space secrets, or Render
      dashboard).
- [ ] `JINA_API_KEY` set the same way, and `ARK_EMBEDDING_PROVIDER=jina` —
      if skipped, the deployed backend silently falls back to the local
      embedder, which this plan's memory cap can't comfortably absorb.
- [ ] `ARK_AGENT_TOKEN` (the real generated value above) set as a secret,
      not committed anywhere.
- [ ] `ARK_DEPLOYMENT_MODE=public` set — confirms the boot-time token gate
      is active.
- [ ] `ARK_LOW_MEMORY_MODE` set as intended for the platform (on for
      Render, already in `render.yaml`; off for Spaces) — see the section
      above for the real, measured tradeoffs before changing either.
- [ ] `ARK_ALLOW_FULL_DISK_ACCESS` confirmed **absent** everywhere.
- [ ] Frontend deployed with `VITE_API_BASE_URL` pointed at the real
      backend URL (Spaces or Render).
- [ ] `ARK_CORS_ALLOWED_ORIGINS` on the backend updated to the real
      frontend URL, backend rebuilt/redeployed.
- [ ] Understood and accepted the ephemeral-storage tradeoff above, for
      whichever platform you deploy to.
