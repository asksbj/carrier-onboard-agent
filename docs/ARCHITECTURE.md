# CarrierOnboard-Agent Architecture Specification (M0 Frozen)

> **Status**: M0 Frozen
> **Scope**: Architecture, Canonical Contracts, LangGraph State & Topology, Adversarial Mock Carriers, and Non-Goals.

---

## 1. System Positioning & Core Boundary

`CarrierOnboard-Agent` operates strictly during the **Onboarding Phase (pre-production integration & sandbox verification)**, never in the live production order-execution path.

1. **Onboarding Phase (AI-Driven, Low-Frequency)**:
   Triggered by an engineer with a new carrier's API documentation and sandbox credentials. The Agent parses the docs, generates a declarative mapping configuration (`CarrierMappingConfig`), executes tests against the sandbox via a deterministic Python runner, self-corrects on failures, and pauses for human approval (`HITL`).
2. **Production Runtime (100% Deterministic, Zero-LLM)**:
   Once approved and frozen, `CarrierMappingConfig` is loaded by the production logistics gateway. Live shipment requests are executed by pure deterministic Python code with zero LLM calls, zero token cost, and zero AI latency.

---

## 2. Resolved Decisions (Open Decisions)

1. **LLM Provider & Routing Strategy**:
   * **Protocol**: Standard OpenAI-compatible API interface via environment variables (`API_KEY`, `BASE_URL`), decoupling business logic from any single vendor.
   * **Dual-Tier Routing**: Configuration reserves two model slots:
     * `FAST_LLM_MODEL`: Used by `doc_parser` and initial `schema_mapper` (can start with `deepseek-chat` or `gpt-4o-mini`).
     * `REASONING_LLM_MODEL`: Used by `self_correction` for error diagnosis and minimal config patching (can share the fast model during early M2 Bring-up, then switch to a stronger model in M3 Eval comparisons).
2. **Primary Real Public Sandbox**:
   * **Target**: **EasyPost** (Test Mode API Key, REST/JSON, covers all four core operations).
   * **Deferred / Non-Goal for M0–M4 Core**: Shippo and DHL are excluded from the primary milestone scope to maintain delivery speed.

---

## 3. Canonical Logistics Schema (Pydantic v2)

All carrier integrations normalize to a minimal, strongly-typed Pydantic v2 contract. Every request carries `request_id`, `carrier_code`, and `idempotency_key`.

### 3.1 Core Operations

| Operation | Key Request Fields | Key Response Fields |
| :--- | :--- | :--- |
| `create_shipment` | `shipper` & `recipient` (`Address`: `name`, `street1`, `street2`, `city`, `state`, `postal_code`, `country_iso2`, `phone`), `parcels` (`weight`, `weight_unit`: `kg\|lb\|g\|oz`, `dimensions`, `dim_unit`: `cm\|in`), `service_level`, `reference_id`, optional minimal `customs` | `shipment_id`, optional `tracking_number`, `status`, `total_charge` (`amount`, `currency` ISO-4217), optional `label_url` |
| `get_label` | `shipment_id`, `label_format` (`PDF\|PNG\|ZPL`), optional `rate_id` | `label_url` or `label_base64`, `label_format`, `tracking_number` |
| `track_parcel` | `tracking_number`, `carrier_code` | `tracking_number`, `canonical_status` (`PRE_TRANSIT\|IN_TRANSIT\|OUT_FOR_DELIVERY\|DELIVERED\|EXCEPTION\|RETURNED\|UNKNOWN`), `events` (`timestamp` ISO-8601 UTC, `location`, `raw_status`, `description`) |
| `cancel_shipment` | `shipment_id` and/or `tracking_number` | `cancelled` (`bool`), `refund_status` (`SUBMITTED\|REFUNDED\|NOT_APPLICABLE\|REJECTED`), `message` |

### 3.2 `CanonicalError` Contract

Every failed sandbox or validation call is normalized into `CanonicalError` before entering the Agent state:

* `error_code` (enum): `AUTH_ERROR`, `VALIDATION_ERROR`, `SCHEMA_MISMATCH`, `CARRIER_BUSINESS_RULE`, `RATE_LIMIT`, `IDEMPOTENCY_CONFLICT`, `UPSTREAM_5XX`, `TIMEOUT`, `UNKNOWN`.
* `retryable` (`bool`): Whether `self_correction` is permitted to patch the config and retry.
* `requires_hitl` (`bool`): Whether the error must immediately trip the circuit breaker and route to human review (e.g., `AUTH_ERROR`).
* `http_status` (`int | None`), `carrier_error_code` (`str | None`), `message` (`str`, redacted and truncated).

---

## 4. Mapping Config DSL (`CarrierMappingConfig`)

The Agent **never generates executable Python code**. It produces a declarative,
JSON-serializable configuration that is validated before deterministic execution. The
[mapping package](MAPPING_DSL.md) implements structural and semantic validation, request and
response mapping, and business error detection.

* **Carrier-Level Config**: `carrier_code`, an HTTP(S) `base_url`, environment-reference-only
  authentication (`bearer | hmac_sha256 | custom_header`), and a nonempty partial mapping of the
  four approved operations. Onboarding acceptance still requires all four operations.
* **Operation-Level Config**:
  * An approved HTTP method and structurally restricted relative `path_template`.
  * Explicit request `content_type` (`application/json`, `application/xml`, or
    `application/x-www-form-urlencoded`) and independent response format (`json` or `xml`).
  * Static headers or the restricted `env:NAME` and `{signature}` placeholders; sensitive headers
    cannot contain raw credentials or signatures.
  * Ordered request and response rule lists. A typed field rule maps exactly one source or JSON
    literal to a target and applies ordered transformers. A typed collection rule maps items using
    field rules only; nested collections are forbidden.
  * Exactly six transformer configurations: `upper`, `unit_convert`, `date_format`, `default`,
    `enum_map`, and restricted scalar `cast`. Transformers are declarative; no arbitrary expression
    or class execution is permitted.
  * Structured error detection uses optional extraction paths and a typed success predicate with
    `eq | ne | in | exists | not_exists` operators.
* **Path Boundary**: Validation checks path lengths, target depth, restricted JSONPath/XPath
  syntax, RFC 6901 escaping, canonical field existence, scope and target conflicts.
  Execution resolves source values and writes object members.
* **Loading and Safety**: M1-003 accepts JSON strings only; YAML is deferred. Loading rejects
  duplicate keys, nonfinite numbers, malformed/oversized/deep inputs, excessive parsed nodes,
  unknown fields and variants, and returns sanitized bounded failures. Per-operation rules and
  per-field transformers are explicitly capped. Each public execution entry point revalidates
  a defensive configuration snapshot. Response mapping checks business errors before mapping
  and validates the result against the canonical response model.

---

## 5. LangGraph State & Node Topology

### 5.1 `AgentState` Contract

1. **Task Identity & Inputs**: `run_id` (also used as Checkpointer `thread_id`), `carrier_code`, `raw_doc_path` / `doc_chunks`, `credential_env_key` (reference only, never raw secret).
2. **Core Artifacts & History**: `parsed_spec` (structured endpoint summary), `mapping_config` (`CarrierMappingConfig`), `attempt_history` (compact log of prior patches and errors to prevent oscillation).
3. **Sandbox Feedback**: `test_results` (pass/fail per operation across all 4 core operations), `last_error` (`CanonicalError`, sanitized & truncated).
4. **Circuit Breakers**: `retry_count` (starts at `0`), `max_retries` (default **`3`**), `step_count`, `max_steps` (default **`15`**), `status` (`PARSING | MAPPING | TESTING | HEALING | AWAITING_HITL | APPROVED | ABORTED`).
5. **HITL Review**: `hitl_reason` (`SUCCESS_READY_TO_FREEZE | CIRCUIT_BREAKER_TRIPPED`), `human_decision` (`APPROVE | REJECT`).

### 5.2 Node Topology & Transitions

```text
[START]
   |
   v
1. doc_parser (FAST_LLM_MODEL)
   |  Extracts structured parsed_spec from raw API docs
   v
2. schema_mapper (FAST_LLM_MODEL)
   |  Generates initial CarrierMappingConfig + local Pydantic check
   v
3. sandbox_runner (Deterministic Python, Zero-LLM) <-------------------+
   |  Executes 4 core ops; redacts & truncates responses               |
   |                                                                   |
   +-- All 4 ops pass ----------------------------------+              |
   |                                                    v              |
   +-- Fatal / non-retryable (e.g. AUTH_ERROR) ---> 5. hitl_review     |
   |   OR retry_count >= max_retries                (Checkpointer      |
   |   OR step_count >= max_steps                    pauses execution) |
   |                                                    |              |
   +-- retryable=True AND retry_count < max_retries     +-- APPROVE -> [END: Frozen Config]
       |                                                +-- REJECT  -> [END: Diagnostic Bundle]
       v
4. self_correction (REASONING_LLM_MODEL)
   |  Reads parsed_spec + attempt_history + last_error; patches config; retry_count += 1
   +-------------------------------------------------------------------+
```

* **Local Pydantic Validation Failures**: Treated as a `SCHEMA_MISMATCH` in `last_error` and routed through `self_correction` (counting against `retry_count`) rather than crashing the graph.
* **Graceful Degradation on `REJECT`**: When aborted, the system exports a diagnostic bundle (`parsed_spec`, latest draft `mapping_config`, `attempt_history`, and `last_error`) so an engineer can manually finish the remaining edge case and verify via the standalone `sandbox_runner`.

---

## 6. Context Hygiene & Safety Invariants

All payload hygiene is enforced **inside `sandbox_runner` before writing to `AgentState`**:

1. **Credential Redaction**: Regex-scrub `Authorization`, `Bearer`, `X-Api-Key`, HMAC signatures, and query-string tokens into `***REDACTED***`.
2. **Binary & Large Payload Stripping**: Strip `label_base64` and similar large blobs, replacing them with byte-size placeholders (e.g., `<base64_omitted: 42KB>`).
3. **Hard Error Truncation**: Strip HTML tags from 5xx/gateway error pages and hard-truncate `last_error.message` to **1,500–2,000 characters**.
4. **Two-Tier Testing Boundary**:
   * **Deterministic CI (`pytest`)**: Stubs LLM boundaries; verifies Pydantic schemas, state transitions, circuit breakers, redaction/truncation, and mock carrier endpoints offline.
   * **LLM Eval Benchmark**: Runs end-to-end against mock/sandbox carriers on demand, reporting `Pass@1`, `Self-Healing Rate`, `Edge-Case Coverage`, token usage, and latency.

---

## 7. Adversarial Mock Carrier Suite (6 Scenarios)

Located in `sandbox/mock_carriers/` as independent FastAPI routers paired with synthetic API docs (easily extensible with new carriers without modifying core Agent code):

1. **`mock_drift` (Doc-API Drift)**: Docs specify outdated field names/paths (e.g., `postal_code` vs actual `zip_code`, `/v1/` vs `/v2/`). Returns HTTP 422 with schema hints. Tests `self_correction`.
2. **`mock_pseudo_200` (Silent Business Failure)**: Always returns HTTP `200 OK` with nested error codes (`{"success": false, "code": "ERR_901"}`) or empty `label_url`. Tests `error_detection` in Mapping DSL.
3. **`mock_xml_hmac` (XML + Custom HMAC Signature)**: Accepts `application/xml` only and validates `X-Carrier-Sign` HMAC-SHA256 + timestamp window. Returns verbose XML errors to verify truncation and header redaction.
4. **`mock_implicit_rules` (Implicit Business Rules)**: Standard requests pass, but boundary cases (e.g., weight > 30kg, specific destination countries) fail with `CARRIER_BUSINESS_RULE`. Tests edge-case handling.
5. **`mock_format_chaos` (Unit & Date Format Chaos)**: Expects `oz` and `in` instead of `kg` and `cm`, and returns non-ISO timestamps (Unix ms or `DD/MM/YYYY HH:mm`). Tests DSL `unit_convert` and `date_format` transformers.
6. **`mock_resilience` (Rate Limit, Idempotency & Auth Breaker)**: Triggers HTTP `429` with `Retry-After`, HTTP `409` on idempotency-key payload mismatch, and HTTP `401` on invalid keys. Verifies deterministic backoff vs. immediate `AUTH_ERROR` circuit-breaking to `hitl_review`.

---

## 8. M0 Non-Goals

* Generating or executing arbitrary LLM-written Python code (`exec` / `eval`).
* Production-runtime LLM calls on live order traffic.
* Webhook signature verification, batch manifest creation, and multi-item HS-code tariff calculation.
* Supporting `Retry with Hint` in `hitl_review` (strictly binary `APPROVE` / `REJECT`).
* Integrating Shippo or DHL in the M0–M4 core pipeline.
