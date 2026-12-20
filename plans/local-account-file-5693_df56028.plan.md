---
name: Local account JSON and separate operator app
overview: Add authoritative readable household configuration without granting viewer administration.
compass_phase: final
compass_tier: one-pager
todos:
  - id: configuration
    content: Validate and synchronize revisioned JSON with stable account IDs.
    status: completed
  - id: operator
    content: Provide a distinct loopback operator app with revision and origin checks.
    status: completed
  - id: verify
    content: Gate lifecycle, concurrency, recovery, permissions, and complete regression suite.
    status: completed
isProject: false
---

# Local account configuration

## Architecture overview with system position

The approved extension to epic #5693 makes a readable local JSON file authoritative
for profile administration. The separately hosted operator app and
`accounts sync --file` share `tvguide/account_file.py`; existing viewer transports
continue reading SQLite. Numeric account IDs remain stable across names, PINs,
enabled state and role changes. The viewer server gains no administrative routes.

RECON: `tvguide/accounts.py:257` and `:334` implement enrollment/PIN changes;
`tvguide/accounts.py:199` archives rather than deletes identities.
`tvguide/db.py:162` stores profiles, sessions and independent history.
`tvguide/config.py:10` derives platform-specific application paths but previously
defined no account configuration file. `docs/accounts.md:104` records the mixed
day/night ToonWorld schedule. Issue tracking and production rollout are coordinated separately;
the worktree starts at `df56028`, not the live checkout.

## Design rationale

Problem: SQLite-only provisioning does not meet the requested simple editable
username/PIN/channel/customization inventory. Target: one local administrative
document feeding the current profile picker, with a quick operator CRUD interface.
The requester explicitly selected this end-state and the separate admin boundary;
no additional planning gate or sign-in workflow is introduced.

An explicit sync was chosen over a background file watcher: an editor's half-written
document must never alter live policy. Startup sync belongs to the separate
operator process, not every viewer request. A standalone stdlib HTTP server avoids
adding dependencies or coupling operator permissions to adult viewer roles.
Reusing SQLite IDs permits intentional adoption of existing histories without an
ambiguous name-based import. Archived IDs are never reusable.

## Scope boundaries

No production profiles/PINs, secrets, service restart, registry writes, deployment,
or main-checkout changes occur here. Production provisioning installs the W.A.R.D
service on loopback port 8724 at `https://ward.tail6c6b32.ts.net`. The operator surface
has no link in viewer navigation. Customization is persisted and exposed as safe
profile preferences; this change does not replace existing device-local settings.

## Integration map

`config.py` adds the platformdirs account-file path. Additive tables hold
customization and a transactional pending JSON publication. Existing credential
entrypoints queue file updates in the same SQLite transaction as their PIN update.
The CLI adds explicit sync. The separate `account_admin` process validates exact
Host/Origin, a same-origin CSRF token and a document etag before replacing a whole
snapshot. Its form uses existing web tokens, tooltips, actual revision/error state,
and loaded/dirty/saving modes; no decorative motion or placeholder telemetry.

## Risks and trade-offs

SQLite and filesystem replacement cannot share a transaction. The database first
commits both account changes and a durable pending document. Atomic file publication
then completes; retries publish pending state before reading stale disk data.
Unexpected noncooperating filesystem edits are detected by their digest and are
never overwritten silently. The operator must preserve that edit and restore its
previous base before retrying. Ordinary permission/disk failures recover by retry.
One database binds one canonical JSON path.

## Decision log

STRESS: empty kids designations remain deny-all; per-profile policy cannot broaden
a kid's access. Removed entries archive history, not media or database identities.
Validation preflights every profile and archived ID before any durable application.
Revision/etag conflicts prevent stale operator tabs and direct stale PIN snapshots
from reverting a viewer change. Full-snapshot writes serialize through SQLite and
an advisory file lock. Legacy administrative mutators fail clearly once JSON is
authoritative, avoiding divergent state. PINs intentionally remain readable only
to the operator surface/filesystem; viewer APIs use explicit safe projections.

Verification: 538 full-suite tests passed, including 147 JSON/operator tests;
the account-file and admin modules measured 99% and 98% statement coverage.
Changed-file lint, JavaScript syntax, systemd unit validation and whitespace
gates passed. Six unrelated pre-existing lint findings
remain unchanged. Hosted browser/identity acceptance is a deployment check.

Follow-up decision: the deployed tailnet grants wildcard network access, so a
distinct service name does not enforce sole-operator administration. W.A.R.D
therefore requires the exact configured `Tailscale-User-Login` header before
dispatching any method or route. Tailscale Serve replaces incoming identity
headers; its Service HTTP/HTTPS layer-7 proxy supports injecting them, as
documented in the [Serve identity contract](https://tailscale.com/kb/1312/serve#identity-headers)
and [Service endpoint documentation](https://tailscale.com/kb/1552/tailscale-services).
Missing, duplicate, tagged-client and other-user identities are denied. Trust
is restricted to the direct Serve-to-loopback upstream; local OS processes are
already administrators. No global tailnet policy, viewer permissions or new
sign-in workflow changes. `deploy/retroguide-accounts.service` pins the operator
login and matches the viewer service's system Python 3.14 environment.
