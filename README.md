# CarrierOnboard-Agent

CarrierOnboard-Agent is intended to help engineers prepare carrier integrations during the
pre-production onboarding phase. Its planned workflow will interpret carrier API documentation,
produce a declarative mapping configuration, verify that configuration against sandbox APIs, and
pause for human approval. Approved configurations are designed for a deterministic production
runtime with no LLM calls.

The detailed system boundary and frozen contracts are documented in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Current status

The Python package provides canonical request and response models for shipment creation,
label retrieval, tracking and cancellation. The deterministic [mapping DSL](docs/MAPPING_DSL.md)
validates JSON configurations, maps requests to dictionaries, detects carrier business errors
and converts JSON or XML responses into canonical models. Try the offline example after setup.

HTTP transport, signing, sandbox verification, carrier integrations, LangGraph workflows and
LLM evaluations are planned.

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
