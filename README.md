# Devin Maintenance Control Plane

This service turns a human-approved maintenance issue in one configured Apache Superset
fork into exactly one tracked Devin remediation session, and exposes a
leadership-readable record of what happened. Humans keep prioritization and merge
decision rights: the service never merges anything and holds no GitHub write credential.

## Architecture

```mermaid
flowchart LR
    GH["Superset fork GitHub issue\nlabels: devin-remediate + low-risk"]
    WH["Docker service\nPOST /webhooks/github"]
    POLICY["Policy gate\nrepository + action + labels"]
    STORE[("SQLite task store")]
    API["Devin v3 Organization API"]
    SESSION["Devin remediation session"]
    PR["Superset fork pull request\nhuman review required"]
    STATUS["GET /tasks and GET /tasks/:id\nstructured JSON + logs"]

    GH -->|"signed issues:labeled webhook"| WH
    WH --> POLICY
    POLICY --> STORE
    POLICY -->|"DEVIN_API_KEY"| API
    API --> SESSION
    SESSION -->|"authorized GitHub connection"| PR
    API --> STORE
    STORE --> STATUS
```

The service owns event validation, policy decisions, session lifecycle tracking, and
reporting. Devin owns repository investigation, code changes, focused validation, branch
creation, and pull-request creation.

## Business problem and operating model

Low-risk maintenance work — small bug fixes, test repairs, dependency maintenance, and
targeted code-quality issues — accumulates in the backlog because senior engineers
prioritize roadmap delivery. The work still carries reliability and developer-
productivity cost.

The operating model is a narrow, pre-approved delegation lane:

1. A human triages an issue and decides it is safe to delegate.
2. The human applies `low-risk` and then `devin-remediate` to the issue.
3. The service validates the event against policy and creates one Devin session.
4. Devin investigates, implements the smallest maintainable fix, runs focused
   validation, and opens a pull request.
5. A human reviews and merges. The service never merges.

### Safety boundary

| Control | Implementation |
|---|---|
| Repository allowlist | Events are processed only when `repository.full_name` equals `TARGET_REPOSITORY` |
| Explicit human approval | Requires the `devin-remediate` label to be the newly added label and `low-risk` to already be present |
| Authenticity | `X-Hub-Signature-256` HMAC-SHA256 verification over the unmodified request body with a constant-time comparison |
| Single dispatch | One task row per `(repository, issue_number)`; duplicate events never create a second session |
| No write access from the service | The service holds no GitHub token; Devin opens the PR through its own configured GitHub connection |
| No auto-merge | The prompt forbids merging, and the service has no merge path |
| Secret hygiene | Secrets come from the environment only, are never logged, never returned by an endpoint, and never enter the prompt |

## Credential setup

Copy `.env.example` to `.env` and fill it in locally. `.env` is git-ignored; only the
blank example is committed.

```text
DEVIN_API_KEY=                 # Devin service-user key (cog_...), Member role
DEVIN_ORG_ID=                  # org-...
WEBHOOK_SECRET=                # high-entropy random string shared with GitHub
TARGET_REPOSITORY=owner/superset
TASK_DB_PATH=/data/tasks.db
ESTIMATED_ENGINEER_HOURS_PER_TASK=2
APP_ENV=development            # enables POST /simulate/issue-labeled
```

Least privilege notes:

- `DEVIN_API_KEY` must belong to a dedicated Devin service user with the Member role and
  permission to create and read organization sessions. It grants no GitHub access.
- The GitHub connection used to open the pull request is configured in the Devin UI and
  should be scoped to the target Superset fork only.
- Generate `WEBHOOK_SECRET` with e.g. `openssl rand -hex 32`. Never paste it into the
  repository, a screenshot, a recording, or a Devin prompt.

## Docker quick start and simulation

```bash
cp .env.example .env
# Fill in DEVIN_API_KEY, DEVIN_ORG_ID, WEBHOOK_SECRET, and TARGET_REPOSITORY.
docker compose up --build
curl -X POST http://localhost:8080/simulate/issue-labeled \
  -H 'Content-Type: application/json' \
  --data @fixtures/issue_labeled.json
curl http://localhost:8080/tasks
curl http://localhost:8080/report
```

The container runs as a non-root user, listens on `8080`, stores SQLite in the `/data`
named volume, receives every secret from Compose environment injection, and exposes a
`GET /health` health check.

The committed fixture uses the placeholder repository `example-owner/superset`. The
simulator applies the same repository allowlist as the real webhook, so either set
`TARGET_REPOSITORY=example-owner/superset` for the simulation run, or edit the
fixture's `repository.full_name` to your fork before posting it. A mismatch is reported
as `202 {"accepted": false, "reason": "repository_not_allowed"}`.

`POST /simulate/issue-labeled` returns `404` unless `APP_ENV=development`.

## Configuring a real GitHub webhook

1. Expose port `8080` over HTTPS (a tunnel such as `cloudflared tunnel --url
   http://localhost:8080` is enough for a demo).
2. In the Superset fork: **Settings → Webhooks → Add webhook**.
   - Payload URL: `https://<public-host>/webhooks/github`
   - Content type: `application/json`
   - Secret: the same `WEBHOOK_SECRET` value the service runs with
   - Events: **Issues** and **Pull requests** only
3. Create the approved issue, finish its acceptance criteria, then apply `low-risk`
   followed by `devin-remediate`.
4. Confirm the delivery shows `202` with `"accepted": true`, then follow the task with
   `GET /tasks/{task_id}`.

To replay a signed request by hand, hash the exact bytes and send them unmodified —
`curl --data @file` strips newlines and will fail verification, so use `--data-binary`:

```bash
BODY=fixtures/issue_labeled.json
SIG="sha256=$(openssl dgst -sha256 -hmac "$WEBHOOK_SECRET" -hex < "$BODY" | awk '{print $NF}')"
curl -X POST https://<public-host>/webhooks/github \
  -H 'Content-Type: application/json' \
  -H 'X-GitHub-Event: issues' \
  -H "X-Hub-Signature-256: $SIG" \
  --data-binary @"$BODY"
```

## Endpoints

| Endpoint | Behavior |
|---|---|
| `GET /health` | Returns `200` and the service version; no secrets |
| `POST /webhooks/github` | Verifies the signature, then applies the policy gate |
| `POST /simulate/issue-labeled` | Development-only fixture input, identical policy logic |
| `GET /tasks` | All tasks, newest first, with aggregate counts by status |
| `GET /tasks/{task_id}` | One complete task record |
| `GET /report` | Leadership-readable JSON report |

Rejected events return `202` with a machine-readable reason and never reach the Devin
client. Reasons: `unsupported_event`, `malformed_payload`, `malformed_event`,
`unsupported_action`, `repository_not_allowed`, `trigger_label_not_added`,
`safety_label_missing`, `issue_not_open`, `issue_is_pull_request`, `duplicate_task`,
`no_matching_task`.
An invalid or missing signature is the one exception: it returns `401`.

## Observability

Each task record carries: `id`, `repository`, `issue_number`, `issue_url`,
`issue_title`, `issue_labels`, `status`, `devin_session_id`, `devin_session_url`,
`pr_url`, `pr_state`, `pr_merged_at`, `review_latency_seconds`, `validation_summary`,
`blocker_reason`, `created_at`, `completed_at`, `elapsed_seconds`, and
`estimated_engineer_hours`.

States:

```text
accepted -> session_created -> in_progress -> succeeded
                                     |             |
                                     v             v
                                  blocked        failed
```

- `succeeded` — Devin provided a PR URL **and** reported at least one validation action.
  It does not mean the PR is merged or production-ready.
- `blocked` — Devin needs human clarification, lacks required access, or the issue
  exceeds the narrow scope.
- `failed` — the Devin API call failed, the session ended unsuccessfully, or the session
  output cannot support a trustworthy outcome record.

Sessions are polled every 30 seconds; unfinished records resume polling on service
start. A validated final `outcome` in the session's structured output is authoritative
and completes the task even while the session itself stays alive waiting for a human —
otherwise a session that opened its PR and then idled would be recorded as `blocked`.

Structured logs are emitted for `task_accepted`, `event_rejected`,
`session_created`, `task_status_changed`, `session_creation_failed`,
`session_poll_failed`, and `pull_request_outcome_recorded`.

### Review outcomes

The same signed endpoint also accepts GitHub `pull_request` events, which is how the
service learns what humans decided about the work it delegated — no GitHub token and no
polling are involved. A `closed` or `reopened` event whose `pull_request.html_url`
matches a task's `pr_url` sets `pr_state` (`merged`, `closed`, or `open`) and, on a
merge, `pr_merged_at` and `review_latency_seconds` (PR opened → merged). Pull requests
the service did not delegate are rejected with `no_matching_task`; the service still has
no ability to merge anything.

### Business-impact proxy

`GET /report`:

```json
{
  "active_tasks": 0,
  "completed_tasks": 0,
  "succeeded_tasks": 0,
  "blocked_or_failed_tasks": 0,
  "success_rate": null,
  "median_elapsed_seconds": null,
  "estimated_engineer_hours_released": 0,
  "delivered_pull_requests": 0,
  "merged_pull_requests": 0,
  "closed_unmerged_pull_requests": 0,
  "pull_requests_awaiting_review": 0,
  "merge_rate": null,
  "median_review_latency_seconds": null,
  "definition": "Estimated engineer hours released equals successful task count multiplied by the configured per-task estimate. It is a planning proxy, not realized savings.",
  "review_definition": "Merge rate and review latency are observed from GitHub pull_request events: the share of reviewed pull requests a human merged, and the wall-clock time from pull request opened to merged. Latency is elapsed time, not reviewer effort."
}
```

`estimated_engineer_hours_released` is a planning proxy — successful tasks multiplied by
`ESTIMATED_ENGINEER_HOURS_PER_TASK` — not measured or realized savings. `success_rate`
and `median_elapsed_seconds` are `null` until at least one task completes.

`merge_rate` and `median_review_latency_seconds` are the opposite: observed outcomes
rather than estimates. `merge_rate` counts merges over *reviewed* pull requests, so a PR
still sitting in review neither helps nor hurts it and is reported separately as
`pull_requests_awaiting_review`; both are `null` until a human closes or merges one.
Review latency is wall-clock time, not reviewer effort — measuring the cost of a review
in engineer-minutes needs data this service cannot see.

## Development

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
ruff check . && ruff format --check .
```

Tests exercise the real policy gate, event parsing, state machine, persistence, and
report math; a fake HTTP transport is used only at the Devin API boundary.

## Limitations and next steps

- Single repository, single label pair, single approval tier.
- No retries, no job queue, no scheduled backlog scans, and no parallel dispatch; a
  crash mid-dispatch is recovered only by resumed polling on the next start.
- Outcome classification trusts Devin's structured session output plus the session's
  pull-request list; it does not independently inspect the PR or CI.
- No status comments back on the GitHub issue.

Next steps: a GitHub App for issue status comments and richer event scopes, a hosted
deployment with managed secrets, policy tiers with per-tier approval requirements
(including human approval before dispatch for higher-risk lanes), retries with
dead-lettering, and portfolio-level throughput and reliability metrics measured against
a control group rather than an estimate.
