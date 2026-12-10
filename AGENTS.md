### CarrierOnboard-Agent Repository Instructions
Applies to the whole repository. Keep this file concise and authoritative as the repo root `AGENTS.md`.

#### 1. Sources of Truth & Execution Protocol
*   **Order of truth**: explicit task requirements > nearest `AGENTS.md` > current code and tests > `docs/` (`ARCHITECTURE.md`, etc.). Do not assume access to external tools or prior conversations.
*   **Read before write**: inspect existing Pydantic models, LangGraph state/nodes, sandbox mocks, and tests before proposing or editing code.
*   **Clarify & plan first**: for multi-file, architectural, or ambiguous tasks, present a brief plan (affected files, contract/state changes, edge cases) and report missing requirements before editing. Do not guess.
*   **Findings need data first**: back every bug claim, root-cause analysis, or eval improvement with concrete evidence (a failing test, minimal repro, trace/log snippet, or benchmark output). Never present speculation as a finding.

#### 2. Workflow, Git & Scope
*   Work on one requested task in a dedicated branch; never implement features directly on `main`.
*   Make the smallest coherent change that meets acceptance criteria. Avoid unrelated refactors, formatting churn, cleanup, dependency changes, and README edits.
*   Preserve Canonical Logistics Schema, LangGraph State contracts, and persistence/checkpoint compatibility unless explicitly required.
*   Do not add infrastructure, third-party dependencies, or external services without explicit approval.
*   Do not commit, push, merge, deploy, rewrite history, or force-push unless explicitly requested.

#### 3. Code Style, Reuse & Anti-Abstraction
*   **Reuse authoritative logic, avoid speculative abstraction**:
    *   Extend existing Pydantic models, Canonical Schema definitions, and shared validators rather than duplicating logic or causing contract drift.
    *   Minimize indirection: no thin wrappers, forwarding-only helpers, or single-purpose base classes/protocols for hypothetical future extension.
*   **Concise & idiomatic Python**: keep functions short, use strict type annotations, and prefer Pydantic v2 for structured LLM outputs and config validation. Comment the *why* (invariants, gotchas), never the *what*.
*   **No shortcuts or dead code**:
    *   Leave no dead code, unused variables, or ad-hoc smoke scripts in the repo.
    *   Leave no placeholder implementations (`# TODO`, stub returns) in production agent code.
    *   Never swallow errors silently (e.g., bare `except:` or empty `except Exception: pass`) or weaken type safety to silence lint/type errors.

#### 4. Sandbox Boundary & Agent Safety Invariants
*   **Mock Sandbox Exemption**: `sandbox/mock_carriers/` is an intentional adversarial simulation target representing quirky external carrier APIs. Deterministic mock endpoints and synthetic error responses are expected there. However, core agent code (`src/` or `agent/`) must never hardcode LLM outputs, fake tool results, or bypass real execution paths.
*   **Loop Circuit Breakers**: Every self-healing or retry loop in LangGraph must enforce an explicit `max_retries` / step budget and route to a deterministic fallback or Human-in-the-Loop (HITL) node on exhaustion.
*   **Context & Payload Hygiene**: External HTTP/XML/HTML responses injected into LLM prompts must be bounded (length-capped and sanitized) to prevent context overflow and secret leakage (API keys/tokens must be redacted from logs and prompts).

#### 5. Debugging, Testing & Validation
*   **Reproduce before fixing**: for any bugfix, first write a failing test or minimal repro that demonstrates the bug, then fix the code so it passes.
*   **Two-tier validation**:
    1. **Deterministic checks (fast, offline, CI-required)**: `pytest` unit & contract tests covering Pydantic schemas, LangGraph transitions (with stubbed LLM boundaries only inside unit tests), config validators, and mock carrier endpoints, plus lint/type checks (`ruff`, `mypy`/`pyright` if configured).
    2. **LLM Eval Benchmark (online, on-demand)**: end-to-end runs against mock/sandbox carriers reporting `Pass@1`, `Self-Healing Rate`, `Edge-Case Coverage`, token usage, and latency. Never claim eval metrics without actually running the suite.
*   **No test gaming**: never delete, skip, or weaken existing assertions or mock away the core logic under test merely to make the suite pass.

#### 6. Handoff
Conclude each task with a concise summary covering:
1. Changes made and affected files.
2. Exact deterministic checks/commands run and their outcomes.
3. LLM Eval benchmark results (if applicable to the task; otherwise state "Not run — deterministic change only").
4. Remaining manual/sandbox QA needed and known risks or out-of-scope follow-ups.
