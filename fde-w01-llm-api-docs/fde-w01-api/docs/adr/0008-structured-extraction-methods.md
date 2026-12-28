# ADR-0008: Three extraction methods with validation and one repair

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
`/extract` turns unstructured text (e.g. an invoice) into JSON the caller can trust. LLMs can return malformed JSON, missing fields, wrong types, or wrong arithmetic. The console exposes three methods so their reliability can be compared.

## Options considered

### Methods (all supported; one is the default)

| Method | How it works | Pros | Cons |
|---|---|---|---|
| `json_mode` | Ask for JSON (`response_mime_type=application/json`); schema described in the prompt | Works on almost any model; simple | Valid JSON is guaranteed, the **shape** is not — fields can be missing or renamed |
| **`json_schema`** | Pass the JSON Schema to the API (`response_schema`); decoding is constrained | Shape enforced by the provider; fewest validation failures | Provider support varies; some schema features (e.g. complex unions) unsupported |
| `tool_call` | Declare a function whose parameters are the schema; force the model to call it | Portable across providers that support tools; natural for agent workflows | Slightly more tokens; arguments can still violate the schema on some models |

### Handling failures

| Option | Pros | Cons |
|---|---|---|
| **Validate with Pydantic, then one repair call with the errors** | Fixes most failures; bounded cost (max 2 calls); honest `repaired` flag | Repair adds latency when needed |
| Return raw output | Cheapest | Caller must validate; pushes the problem downstream |
| Retry until valid | Highest success rate | Unbounded cost and latency |

## Decision
**We will support all three methods with `json_schema` as the default, validate every result against one Pydantic `Invoice` model, attempt at most one repair call (sending the validation errors back), and return a uniform envelope: `data`, `valid`, `method`, `repaired`, `errors`, `warnings`, `usage`, `costUsd`, `latencyMs`.** Business-rule checks (sum of line items, subtotal + tax = total) produce `warnings`, not failures.

## Reasons
1. One Pydantic model is the single source of truth: it generates the JSON Schema for `json_schema`/`tool_call`, and validates all three.
2. `json_schema` gives the strongest guarantee where supported; the other two remain for comparison and portability.
3. A bounded single repair balances reliability and cost.
4. `valid`/`repaired`/`errors` make reliability **measurable**, which is the point of having three methods.
5. Schema-valid is not the same as correct — arithmetic checks catch plausible-but-wrong numbers.

## Consequences
- **Positive:** callers get one predictable contract regardless of method.
- **Negative:** usage and cost include the repair call when it happens; usage records both calls.
- Extraction runs at temperature 0 and is cacheable; the cache key includes `method` and `schema_version`.

## Revisit when
New document types are added — introduce a schema registry (`schema` parameter) instead of a fixed `Invoice` model.
