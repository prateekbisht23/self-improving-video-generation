# Self-Improving Video Editing Agent

**An AI video editor that grades its own work with an independent evaluator, learns each creator's preferences,
and improves itself only through controlled experiments that a human approves.**

Give it raw footage and a sentence ("a 20-25 s short about why this mission matters, captions on"). It plans the
edit, applies validated editing operations, renders a vertical (9:16) short with FFmpeg, and then a separate
evaluator scores the result with timestamped evidence. When failures pile up, an improvement loop diagnoses them,
proposes a new agent configuration, and tests it against the current one on a 30-task benchmark, with regression
gates, an A/A noise control and a held-out split. Most of its proposals get rejected, and that's by design.

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-agents-1C3C3C?logo=langchain&logoColor=white)
![LangSmith](https://img.shields.io/badge/LangSmith-tracing-1C3C3C?logo=langchain&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-rendering-007808?logo=ffmpeg&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-dashboard-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-pgvector-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-RQ%20workers-DC382D?logo=redis&logoColor=white)
![Tests](https://img.shields.io/badge/tests-pytest-0A9EDC?logo=pytest&logoColor=white)

![Raw interview footage and one instruction become a captioned 9:16 short; the agent's version history shows what measurably improved](docs/images/hero.png)

---

## Contents
- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [The self-improvement loop](#the-self-improvement-loop)
- [Results](#results)
- [Hard problems worth reading about](#hard-problems-worth-reading-about)
- [Quickstart](#quickstart)
- [Project layout](#project-layout)

## What it does

| | |
|---|---|
| **Understands footage** | Scene detection, Whisper transcripts with word timings, loudness/silence analysis, and a vision model describing every scene. All of it is indexed for hybrid (keyword + semantic) search. |
| **Edits through typed operations** | The LLM never writes FFmpeg commands. It plans, then emits operations (`select_clip`, `trim_clip`, `set_audio`, ...) that are validated before they touch the timeline. Every change is an immutable version. |
| **Renders deterministically** | A timeline compiles to one FFmpeg filtergraph: 9:16 crop, colour look, transitions, word-synced captions (libass), audio modes and EBU R128 loudness. Same timeline, same file. |
| **Evaluates independently** | A separate evaluator (its own prompts and its own version) measures the *rendered file*. It runs deterministic checks (duration, black/frozen frames, cuts through words, audio dropouts...) plus model judges, and every check links to timestamped evidence. |
| **Remembers the creator** | Feedback ("captions at the top", "cut faster") becomes preferences with confidence, scope and history. The agent uses them on the next edit and records which ones it used. |
| **Improves itself, carefully** | Failure clustering → diagnosis → a candidate config → interleaved benchmark runs → regression gates → held-out check → **human approval**. Agent versions are content hashes of prompts and policy. |

### The editor
Preview, a timeline with the agent's reason for every clip, evaluation issues marked on the timeline, version history and feedback.

![Editor: preview, timeline, evaluation](docs/images/editor.png)

### Independent evaluation with evidence
Each failed check states what it measured, how (deterministic, signal, or model), and when it happened in the video. Here the judge doesn't let the edit off: it still opens with filler ("Sure, yeah…") and ends mid-sentence.

![Evaluation report with timestamped evidence](docs/images/evaluation.png)

### Creator memory
Preferences learned from feedback, with confidence that grows with evidence and fades with time, plus a session/active/rejected lifecycle. The top one came from a single correction ("the captions cover the speaker's head"), and the next edit put them below the face.

![Creator memory](docs/images/memory.png)

## How it works

```mermaid
flowchart LR
    U[Next.js dashboard] -->|HTTP| API[FastAPI]
    API -->|enqueue| Q[(Redis / RQ)]
    API <--> DB[(PostgreSQL + pgvector)]
    Q --> W[Workers]
    W --> P[Perception<br/>scenes · Whisper · vision · loudness]
    W --> E[Editing graph<br/>LangGraph: plan → typed ops → repair]
    E --> R[FFmpeg renderer<br/>Timeline → filtergraph]
    R --> V[Evaluation graph<br/>deterministic checks + model judges]
    V --> M[Memory graph<br/>feedback → preferences]
    V --> I[Improvement graph<br/>diagnose → candidate → experiment]
    I -->|human approves| REG[Agent version registry]
    REG --> E
```

**The editing graph** (LangGraph): `load_context → load_memory → plan → compile_plan → next_action ⇄ execute → check → render`.
Rejected actions go to a tool-calling **repair** loop. Every repair action goes through the same validation as a planned one,
and step/repair budgets guarantee the run ends. Every attempted action is logged, including rejected ones, along with
the agent version, model IDs and the LangSmith trace.

Design rules that hold everywhere:
1. **LLMs produce typed objects, never commands.** Plans and actions are Pydantic-validated before anything runs.
2. **Source media is immutable.** Every derived file is new, and every timeline change is a new version.
3. **Evaluation is independent of editing.** It gets separate prompts and a separate model config, and it sees the render and the edit decision list, never the agent's reasoning.
4. **Every model sits behind `get_chat_model(role)`.** Ollama (local) or a hosted provider such as Gemini is a config change, not a code change.

## The self-improvement loop

![Self-improvement dashboard: agent versions, candidates rejected by the gates, and a human-approved promotion](docs/images/improvement.png)

```mermaid
flowchart LR
    F[Failed checks<br/>across runs] --> C[Cluster]
    C --> D[Diagnose<br/>replay failing sessions]
    D --> P[Propose ONE config change<br/>knobs + prompt addenda]
    P --> X[Interleaved benchmark runs<br/>baseline vs candidate]
    X --> G{Regression gates<br/>vs A/A noise control}
    G -->|fail| RJ[Rejected, with evidence]
    G -->|pass| H[Held-out tasks]
    H --> HU{Human decision}
    HU -->|approve| PR[Promote: new active version]
    HU -->|decline| DC[Declined]
```

- **A version is a hash.** `editing-agent-<release>+sha256(prompts, addenda, non-default knobs)`. Edit a stored config and it no longer matches its name, so it's refused.
- **The loop can only turn knobs that humans built and tested.** It can't write code, touch the evaluator or see the holdout.
- **A/A control inside every experiment.** When a change can only affect some tasks, the rest run identical code. How often a check flips on *those* tasks is the noise floor, and a real improvement has to beat it (one-sided binomial, α = 0.05).
- **Holdout enforced at the data layer**, and promotion always needs a human.

Every gate decision, flip count and held-out result is on one page:

![Experiment: regression gates, A/A control, held-out tasks and the human decision](docs/images/experiment.png)

## Results

All numbers come from this repo's own runs. Details and caveats are in [`docs/learn/`](docs/learn).

| | |
|---|---|
| **Benchmark** | 30 tasks: 18 development / 6 validation / 6 held-out, across talking-head, explainer, interview and reference-style edits |
| **Experiments** | 9 so far: **1 promoted**, 6 rejected by the gates, 1 declined by a human after the holdout, 1 abandoned |
| **The promotion (v0.2 → v0.3)** | `style.caption_match` 0% → **100%** on reference tasks (p < 0.001 against the A/A control); `technical.black_frames` 75% → 100%; holdout caption match 0% → 100% |
| **Measured noise** | Per-check flip rates of **up to ~30%** on identical code between runs. Single-run comparisons can't see through that, which is why the A/A control exists |
| **Next-action prediction** | Logistic regression **0.80 top-1 / 0.99 top-3**, against 0.28 / 0.47 for an LLM asked the same question (validation split, 105 actions) |
| **Audio at the cuts** | Renderer fix: silent dropouts at cuts **8 of 9 → 0**. Continuous-audio mode: audible music jumps **6 of 9 → 0** on a fast-cut montage |

## Hard problems worth reading about
Each of these is written up with the numbers, the dead ends and the fix:

- **The accidental A/A test.** A candidate whose change could only reach 4 of 24 tasks still "moved" checks by ±13 to 26 points on the other 20. The fix was scoped knobs and an in-experiment noise control. → [`19-experiments-gates-and-promotion.md`](docs/learn/19-experiments-gates-and-promotion.md)
- **The evaluator was wrong, not the agent.** Every render flagged for frozen frames was a still shot in the source. Fixing the check introduced a new false fault (motion outside the 9:16 crop), and that needed fixing too. Stored renders were re-scored instead of re-run. → same note
- **Two good ideas fought each other.** Duration repair and sentence snapping kept undoing each other (25.8 → 15.9 → 30.0 → 19.0 s) until the edit stopped rendering. → same note
- **Resumed runs replayed other tasks' results.** A LangGraph graph invoked inside a checkpointed node inherits the checkpointer and is replayed by position. Tasks "finished" in 0.1 s with other tasks' scores. → same note
- **"The audio is getting cut."** It turned out to be two problems: a renderer bug inserting 3-66 ms of silence at almost every cut, and music jumping between moments. The planner ignored the new option twice, and the first version of the new check passed a fix that still sounded wrong. → [`21-audio-at-the-cuts.md`](docs/learn/21-audio-at-the-cuts.md)

## Quickstart
Requires Docker, [uv](https://docs.astral.sh/uv/), [Bun](https://bun.sh) and an FFmpeg built with libass/freetype
(see [`docs/learn/01-ffmpeg-ffprobe.md`](docs/learn/01-ffmpeg-ffprobe.md)).

```bash
cp .env.example .env                 # model providers + LANGSMITH_API_KEY
docker compose up -d                 # Postgres :5433, Redis :6380
uv sync && uv run alembic upgrade head
uv run python scripts/fetch_samples.py               # public-domain / CC BY sample footage

uv run python -m services.worker.worker              # terminal 1: background jobs
uv run uvicorn services.api.main:app --port 8010     # terminal 2: API (docs at /docs)
cd apps/web && bun install && bun dev                # terminal 3: http://localhost:3010
```

Create a project, upload footage, describe the edit, then inspect the render, its evaluation and the agent's
versions, and give feedback. A guided tour is in [`docs/demo.md`](docs/demo.md).

<details>
<summary>Benchmark, improvement loop and tests</summary>

```bash
uv run python -m benchmarks.runner --split development validation
uv run python -m benchmarks.runner --split holdout --allow-holdout      # final assessment only

uv run python -m improvement.cli status        # versions, experiments, promotions
uv run python -m improvement.cli start         # one full improvement cycle (stops for human approval)
uv run python -m improvement.cli submit --by <name> --set knob=value --target <check> --hypothesis "..."
uv run python -m improvement.cli register --set knob=value --rationale "..."   # try a candidate in the app

uv run pytest                                  # unit + integration
```
</details>

## Project layout

```
perception/   scene detection, Whisper, loudness/silence, vision descriptions, hybrid search
agent/        LangGraph graphs (editing, memory), versioned AgentConfig, prompts, next-action prediction
editing/      Timeline schema, typed operations, captions, snapping
rendering/    Timeline → FFmpeg filtergraph (deterministic)
evaluation/   evaluation graph: technical, temporal, audio, captions, style checks + model judges
memory/       preference extraction, storage, retrieval with scope and conflict resolution
improvement/  clustering, diagnosis, candidates, experiments, gates, promotion, CLI
benchmarks/   30 tasks (dev / validation / holdout) and the runner
services/     FastAPI app and RQ workers
apps/web/     Next.js dashboard
docs/learn/   21 build notes, one per concept (FFmpeg → LangGraph → evaluation → self-improvement)
```

![Comparing two agent versions: the config diff and the experiment that justified it](docs/images/compare.png)

## Documentation
- [`prd.md`](prd.md): requirements · [`docs/plan.md`](docs/plan.md): implementation plan · [`docs/architecture.md`](docs/architecture.md): architecture
- [`docs/learn/`](docs/learn): build notes, from FFmpeg filtergraphs and Whisper to LangGraph checkpointing, independent evaluation, creator memory, experiments and promotion

## Status
| Phase | Scope | Status |
|---|---|---|
| 0 | Foundation & technical spike | done |
| 1 | Multimodal media intelligence | done |
| 2 | Editing agent & FFmpeg renderer | done |
| 3 | Independent evaluation engine | done |
| 4 | Creator memory & predictive editing | done |
| 5 | Failure diagnosis & self-improvement | done (active: `editing-agent-0.3+20c1ce52b422`) |
| 6 | Frontend, integration & demo | in progress |

## Credits
Sample footage is public domain or Creative Commons (NASA, NIOSH/CDC, FBI, CBP, Wikimedia Commons contributors).
Sources and attribution for every clip are in [`samples/manifest.yaml`](samples/manifest.yaml).
