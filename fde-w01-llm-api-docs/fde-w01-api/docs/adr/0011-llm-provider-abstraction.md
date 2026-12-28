# ADR-0011: LLM provider interface with Gemini and mock

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
The project uses Google Gemini, but must run and be tested without an API key, network, or cost. The response metadata already includes `provider`, suggesting more than one provider.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Own small `LLMProvider` protocol + Gemini adapter + mock** | Tiny surface (generate, stream, extract); full control; deterministic tests; no extra dependency | We write the adapters |
| Call the `google-genai` SDK directly everywhere | Least code | Tests need the network or heavy patching; vendor lock-in spread through the code |
| LiteLLM | One API for 100+ providers | Large dependency; hides provider-specific structured-output features we want to compare |
| LangChain | Rich ecosystem | Heavy abstraction for three operations; harder to see what's happening |

## Decision
**We will define an `LLMProvider` protocol with `generate`, `stream`, and `extract`, implement `GeminiProvider` (official `google-genai` SDK) and `MockProvider`, and pick one at startup from `LLM_PROVIDER=gemini|mock`.** Model names are reported as `provider/model` in usage.

## Reasons
1. The whole test suite runs offline, fast, and free.
2. Only `llm/` knows about Gemini — switching or adding a provider touches one folder.
3. The mock can be **scripted** (slow streaming to test Stop; broken JSON to test repair), which a real model cannot reliably do.

## Consequences
- **Positive:** reproducible tests and demos; cheap development.
- **Negative:** the mock can drift from real behaviour — a small set of `@pytest.mark.live` contract tests runs against Gemini when a key is present.
- Provider errors are mapped to `502 upstream_error` and recorded in the ledger.

## Revisit when
More than two providers are needed, or routing/fallback between providers is required — consider LiteLLM then.
