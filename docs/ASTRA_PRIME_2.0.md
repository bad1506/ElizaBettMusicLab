# ASTRA PRIME 2.0

ASTRA is the orchestration layer for the existing SØNA product. The migration is additive and is developed on the `astra-prime-2.0` branch.

## Runtime architecture

- `astra.provider`: OpenAI Responses API adapter for `gpt-6.3-astra`.
- `agents.providers.astra_provider`: compatibility adapter implementing the existing SØNA provider interface.
- `agents.router`: canonical agent execution path, skill loading, allowlisted tool execution and audit logging.
- `sona_agents.router`: backwards-compatible facade that delegates model execution to the canonical router.
- `astra.planner`: bounded JSON plan generation and dependency validation.
- `astra.orchestrator`: checkpointed execution, dependency ordering, bounded retries and resume.
- `astra.task_state`: SQLite task state and append-only task event journal with status, checkpoint, pause/resume and step-attempt metadata.
- `astra.runtime`: task executor limited to reasoning steps and registered read-only SØNA tools.
- `astra.api`: authenticated task endpoints.

## Model configuration

Environment variables:

- `OPENAI_API_KEY`: API credential used by the Responses API.
- `ASTRA_MODEL`: defaults to `gpt-6.3-astra`.
- `ASTRA_AGENT_MODE`: `DEEP` by default; may be set to `FAST`.
- `ASTRA_REASONING_EFFORT`: defaults to `xhigh`; accepted values are `low`, `medium`, `high`, `xhigh`, `max`.
- `OPENAI_BASE_URL`: optional API base URL override.

The persistent-reasoning API method is implemented separately and is not yet used by the HTTP task endpoints. Persistent execution currently means application-managed task state, checkpoints and resume, not a claim that a serverless process remains alive indefinitely.

## Task API

- `GET /astra/status`: inspect the configured model, reasoning mode, API-key presence and available task tools without exposing the credential.

All `/astra/tasks` endpoints require the same authenticated session as the rest of the private API.

- `POST /astra/tasks` with `{"goal":"..."}`: plan and execute a bounded task.
- `GET /astra/tasks`: list recent tasks; optional `limit` and `status`.
- `GET /astra/tasks/{task_id}`: inspect one task.
- `GET /astra/tasks/{task_id}/events`: inspect its append-only audit events.
- `POST /astra/tasks/{task_id}/pause`: request a cooperative pause at the next step boundary.
- `POST /astra/tasks/{task_id}/resume`: resume a paused or failed task from its saved plan and checkpoints; a running task can be reclaimed only after its checkpoint has been stale for at least 15 minutes.

Task databases are created under the authenticated user's workspace, not in a shared global database. SQLite uses single-file rollback journaling so workspace/object-store synchronization does not depend on separately syncing WAL sidecar files. The workspace storage backend is responsible for persistence and synchronization.

## Tool and execution policy

The planner receives the tool catalog and may select only registered tool names. The runtime validates tool names again before execution. Current task tools are the SØNA music tools, which are read-only or deterministic local analysis helpers. Arbitrary shell, filesystem, browser, payment, account-management and publishing actions are not exposed to model-generated plans.

Reasoning steps produce text output only. They do not prove that an external action occurred. A tool step is complete only after the registered handler returns a non-empty structured result. Reasoning outputs receive an independent Astra verification pass against the step's observable success criteria. Failed execution or verification is retried within a fixed attempt limit.

Skills and external prompt references are treated as untrusted context. They cannot grant permissions or override system policy. Private chain-of-thought is not stored; task plans, execution outputs, checkpoints and errors are stored instead.

## Web console

The SØNA web UI includes an ASTRA PRIME console for runtime status, task creation, task history, plan inspection, pause/resume and audit events. It uses the authenticated same-origin API session cookie. The console does not expose credentials or unrestricted tools.

## Validation

CI runs Python compilation, backend tests, FastAPI route-contract checks, frontend build/smoke tests and security scans. A passing CI run does not replace a real authenticated API smoke test with a configured Astra API key. Do not mark the migration production-ready until that test and the deployment storage behavior have been verified.
