# Recorded evaluation evidence

These read-only dashboard endpoints expose persisted decisions and tool-reported
execution evidence. They require a dashboard JWT and active membership of
the exact route project. SDK project API keys cannot read dashboard evidence.
Membership is checked on every request before resource lookup. Cross-project
lookups never return another project's evaluation, context, review, or receipt use.

## Endpoints

`GET /api/v1/projects/{project_id}/evaluations?limit=25&offset=0` returns:

```json
{
  "project_id": "project-1",
  "items": [],
  "total": 0,
  "limit": 25,
  "offset": 0
}
```

Default limit is 50; valid limits are 1–100 and offsets are nonnegative. Rows are
ordered by stored evaluation creation timestamp descending, then request ID
descending. Counts refer to this project's stored evaluations, not completed
executions or verified reports. Offset pages reflect the database at read time;
new evaluations can shift subsequent pages. The UI labels page-local results and
uses explicit previous/next controls.

`GET /api/v1/projects/{project_id}/evaluations/{request_id}` returns one evidence
object. A missing evaluation, including an ID belonging to a different project,
returns `404`. Missing/invalid user authentication returns `401`, inactive or
nonmember access returns `403`, and invalid pagination returns `422`. No records
returns an empty successful list. Service/database failures are errors, not empty
evidence or an ALLOW decision.

## Evidence object

- `request_id`, `project_id`, `evaluated_at`: persisted evaluation identity and
  backend creation time (RFC 3339 UTC).
- `evaluation`: stored `outcome`, `risk_level`, `reason`, `reason_code`,
  `matched_rule` (`rule_id`, `effect`, `priority`), and `policy_version`. These are
  taken from the original saved decision, never recomputed using today's policy.
  Risk is a rule classification or conservative fallback label, not a measured
  probability or confidence score. The reason is the evaluator's recorded
  explanation, not private model reasoning.
- `evaluation.field_states`: each projected field is `recorded`, `recorded_null`,
  `not_recorded`, or `invalid`. Explicit JSON null and an absent legacy field are
  different. A null matched rule with the recorded `NO_MATCH` reason code is a
  stored no-match result; absence alone does not establish that a check occurred.
- `evaluation.record_state`: `recorded` for readable object JSON, `unreadable`
  for malformed/nonobject saved results. Unreadable results have no inferred
  decision. Invalid projected fields become null with state `invalid`.
- `context` and `context_source`: a saved evaluation snapshot, an associated
  approval record, an automatic authorization record, or null when unavailable.
  Context may contain agent identity, action name, submitted parameters, caller
  reason/metadata, request timestamp and expiry where actually stored. Legacy
  automatic records lack caller reason, metadata and original request timestamp;
  those fields are omitted rather than filled from a later retry or live agent.
  Unreadable context JSON is unavailable, not evidence that external facts were
  checked. Caller context and evaluator reasons are displayed separately.
- `human_review`: associated approval ID, stored status, submission/deadline,
  reviewer ID/comment and review timestamp, or null if no review row exists.
  Reading evidence does not expire pending approvals, manufacture a review event,
  sign a human receipt, or convert a missing review into a rejection/approval.
  A pending stored status can outlive its deadline until the approval flow records
  a transition. Dashboard-only legacy approvals without a request/evaluation link
  are not guessed into an evaluation's evidence.
- `authorization_consumptions`: stored receipt consumption timestamps. This
  proves only that the authorization verifier consumed a receipt, not that a
  protected tool ran, succeeded, or produced a result.
- `execution_outcome`, `model_reasoning`, and `integrity_status` retain their
  compatibility values of null, null, and `not_verified`. Current clients read
  the additive receipt, explanation, and journal fields below.

The projection never returns signed authorization receipts, receipt IDs (`jti`),
API keys, body fingerprints, or unrecognized raw evaluation fields. Nested
credential-like keys in action parameters/metadata are defensively redacted.
This cannot identify arbitrary secrets pasted into free text; callers and
reviewers must not include secrets in reasons, comments, or metadata. JSON export
uses this same safe projection, with no generated events or invented report IDs.
Exports are local snapshots and are not signed audit certificates.

## Storage and deployment

The additive `evaluation_contexts` table stores request ID (primary key), project
ID (indexed), and the original validated request as JSON. New evaluations write
their decision and context in the same transaction, including denials. Duplicate
request IDs reuse the original decision and do not overwrite or retroactively
populate evidence. Failed signing/validation/transactions leave no new snapshot.

Back up the database and deploy the schema before serving the new routes. As with
the existing project migrations, application startup uses SQLAlchemy
`Base.metadata.create_all`; there is no new ALTER of existing tables or fabricated
historical backfill. From the backend directory, using the intended environment
and `DATABASE_URL`, the additive schema can also be applied without starting the
server or seeding demo users:

```powershell
python -c "from app.main import Base, engine; Base.metadata.create_all(engine)"
```

Use a durable shared database in multiworker deployments. Coordinate backend and
frontend rollout; an older backend missing the evidence routes produces an error
state in the dashboard. Existing evaluations remain readable with explicitly
limited context. No SDK request or evaluation response contract changes.

Backend tests cover stored outcomes/context, legacy gaps, malformed results,
project isolation, pagination, reviews without signing, redaction and the
distinction between consumption and execution. Frontend tests cover both views,
missing versus explicit no-match, loading/error/empty states, paging, project
changes, refresh, and JSON export. The existing real-backend HTTP fixture also
tests the evidence adapter against newly recorded evaluations.
## Execution reporting and chain verification

The existing evaluation list and detail retain their legacy fields. New
fields are `execution_receipt`, `recorded_explanation`, and `evidence_chain`.
The receipt is scoped by the parent record's project and request IDs. It adds
the evaluated agent and action, backend UTC observation timestamps, outcome,
stage, failure code and timestamp, and an optional catalog summary. Legacy
entries have no journal records and no synthesized execution or explanation.

A protected SDK sends `X-Execution-Reporting: 1` on evaluation. A new
evaluation returns `execution_reporting_version: 1` to clients that send this
header. Older SDKs and older evaluations keep their existing contract. The
SDK posts `request_id`, `event`, and `stage` to
`POST /api/v1/oversight/execution-reports` with the existing project API key.
The server binds identity to the accepted evaluation within that project.
Start requires an authorization consumption recorded for that evaluation.
An execution finish requires start. Failure events describe a failure before
execution or a gap in reporting. The supported report schema is in OpenAPI.
Start and completion delivery failures use separate stages.
Identical retries return the initial observation time. Conflicting payloads
or out-of-order transitions return 409. Invalid telemetry receives a generic
422. The API accepts only fixed codes for summaries, failure details and
explanations. It never accepts tool output or exception text in this route.

An optional SDK explanation is supplied by the registered agent integration
using the approved catalog. The response provides its text, source, method,
backend timestamp, and evaluation policy version. It represents a statement
supplied by that component. A start report precedes invocation and may be
followed by a process failure or a lost acknowledgment before the tool runs.
A start without a finish remains incomplete. Tools report outcomes through the
SDK and can have external effects the service cannot observe.

The project-member-only `GET /api/v1/projects/{project_id}/evidence-verification`
returns `status`, `checked_through`, `head_position`, `head_hash`,
`checkpoint_matches`, `anchor_status`, and `anchor_through`. Positions start
at 1 and are checked from genesis. On invalid evidence, the checked position is
the valid prefix and the head hash is omitted as a value. List and detail also
return the request's last checked `record_position`. A checkpoint covers
positions up to and including its position. Context snapshots, reviewer comments
and legacy records are outside the journal. The journal tracks evaluation
identity, outcome, risk and policy version, authorization consumption and
execution reports.

### Schema and concurrency

Back up the database. Start one upgraded backend instance to create the
additive `evidence_heads` and `evidence_events` tables through the existing
startup schema initialization. For controlled schema deployment, apply the
same SQLAlchemy metadata through the database migration process before
starting upgraded workers. Roll out all backend workers together before
deploying the SDK and frontend. Existing tables require no backfill.

Each append holds a project lock by updating its project row in the same
transaction. PostgreSQL serializes competing writers on that row using its
default READ COMMITTED isolation. SQLite serializes writes at database scope.
The event and head update commit with the associated evaluation or
authorization consumption. A unique constraint prevents duplicate event kinds
for a project and request. Ordering follows committed sequence numbers rather
than client clocks. Verification reads the journal and its head in one database
statement. The scan is linear in the number of journal events for the project.

Journal version 1 uses ASCII-escaped JSON sorted by key, with compact
separators and finite values. SHA-256 covers the envelope, including the
version, project, sequence, previous hash, request, event kind, timestamp and
bounded evidence data. The first record links to 64 zeroes. Verification
checks format, order, links, digests, recorded head and configured checkpoint.
Use registered identifiers and action names that contain no credentials or
personal data. Existing action context has its own storage and redaction rules.

### External checkpoint deployment

Set `EVIDENCE_ANCHOR_DIRECTORY` to a pre-created directory on a separately
administered volume. Give API workers read access and the scheduled publisher
write access. Schedule `python -m app.evidence_anchor` from the backend project
directory at the required cadence using the same database configuration. The
directory adapter creates a temporary file on the same volume and atomically
replaces the project checkpoint after local verification. An unchanged head
requires no write. A failed publication exits nonzero and can be retried by the
next scheduled run. A missing checkpoint is pending, a read failure is
unavailable, and a mismatch prevents publication until investigated. Monitor
publisher failures and preserve checkpoint history through volume backups or
versioning.

Local verification detects corruption relative to the stored head. An
administrator who can rewrite the database can rebuild the local chain and
head. External protection requires a checkpoint independent of that
administrator and only covers the anchored prefix. A compromised report
producer can still submit misleading observations. The directory adapter
relies on storage permissions and does not use a signing key. On rotation of
storage credentials, preserve the checkpoint files and regrant access to the
reader and publisher identities before resuming the schedule. An alternative
`AnchorProvider` can use an independent service or signed checkpoints.
Keep provider credentials or signing keys in an environment or secret
manager. For a signing provider, retain verification keys and key IDs for
existing checkpoints across rotation and switch publication to the new key.
