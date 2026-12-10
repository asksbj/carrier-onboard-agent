# CarrierOnboard-Agent

CarrierOnboard-Agent is intended to help engineers prepare carrier integrations during the
pre-production onboarding phase. Its planned workflow will interpret carrier API documentation,
produce a declarative mapping configuration, verify that configuration against sandbox APIs, and
pause for human approval. Approved configurations are designed for a deterministic production
runtime with no LLM calls.

The detailed system boundary and frozen contracts are documented in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Current status

The repository currently provides only the Python engineering foundation: an installable typed
package, locked development dependencies, deterministic linting, formatting, type checking and
tests, plus CI configuration.

Carrier schemas, mapping configuration, sandbox execution, LangGraph agent workflows, carrier
integrations, and LLM evaluations are planned but are not implemented yet.

## Prerequisites

- Python 3.12
- [uv](https://docs.astral.sh/uv/)

## Local development

Install the project and its locked development dependencies:

```bash
uv sync --locked
```

Run the deterministic verification suite:

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy src tests
uv run --locked pytest
```

## License

Licensed under the [Apache License 2.0](LICENSE).
