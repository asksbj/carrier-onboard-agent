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

The local HTTP sandbox provides seven independent [mock carrier APIs](sandbox/docs/) for
shipment creation, labels, tracking and cancellation. Carrier clients, request signing, automated sandbox verification, real carrier
integrations, LangGraph workflows and LLM evaluations are planned.

## Prerequisites

- Python 3.12
- [uv](https://docs.astral.sh/uv/)

## Local development

Install the project and its locked development dependencies:

```bash
uv sync --locked --group sandbox
```

Run the deterministic verification suite:

```bash
uv run --locked --group sandbox ruff check .
uv run --locked --group sandbox ruff format --check .
uv run --locked --group sandbox mypy src sandbox tests
uv run --locked --group sandbox pytest
```

Run the seven-carrier mapping integration tests on their own with

```bash
uv run --locked --group sandbox pytest tests/test_sandbox_mapping_integration.py
```

These offline tests map canonical requests, call the sandbox endpoints in-process via ASGI,
and check canonical responses and blocking detector outcomes.

## License

Licensed under the [Apache License 2.0](LICENSE).
