# Local account file and operator app

RetroGuide can use one readable JSON file for account administration. The CLI
and a separate operator webapp synchronize that file into the existing SQLite
profiles; the normal viewer server has no account administration endpoints or links.
Readable PINs are intentional household settings, not secrets, on this
Tailscale-only application. Viewer APIs still never return PINs or PIN verifiers.

## File and schema

The default path is `platformdirs.user_config_dir("RetroGuide") / "accounts.json"`:
normally `/home/dev/.config/RetroGuide/accounts.json` for the `dev` Linux user.
`XDG_CONFIG_HOME` changes the directory. `--file` selects an explicit path;
`--config` still selects the unrelated TOML config, not an account file or database.
The database remains `~/.local/share/RetroGuide/retroguide.db` (or `XDG_DATA_HOME`).

Start from [accounts.example.json](../accounts.example.json), which contains no
household identities or PINs. Create the directory/file locally before syncing;
a missing file is an error, never a request to delete every account.

The complete document contains:
- `version`: exactly `1`.
- `revision`: nonnegative integer maintained by successful syncs and PIN changes.
  Keep the latest value when making a direct edit. Do not copy an old revision
  over a newer file; stale revisions fail instead of reverting PINs.
- `kids_channels`: explicit channel slugs, initially `[]`. This grants all kid
  profiles access to those **entire** channels. No automatic designations.
- `accounts`: the complete active/disabled profile inventory. Removing an entry
  archives its database identity and retains text history and progress.
  An empty list intentionally archives every remaining profile.

Each account contains:
- `id`: positive, stable numeric SQLite account ID, never changed on rename.
  To adopt an existing profile and its history, use its ID from `accounts list`.
  Otherwise choose an unused ID above **all** existing/archived IDs. The operator
  app assigns new IDs automatically. Archived IDs cannot be reused.
- `username`: unique case-insensitive picker name (1–80 characters).
- `pin`: a readable string of 4–12 digits, preserving leading zeroes, or `null`
  to require explicit first-login enrollment.
- `role`: `adult` or `kid`; `enabled`: a JSON boolean.
- `avatar`: optional picker text/emoji, default `📺`.
- `channels`: exactly `{"allowed":"all"}` for adults or
  `{"allowed":"designated"}` for kids. Per-account settings cannot designate
  a channel or broaden a kid's global policy.
- `customization`: an object with optional `era` (`70s`, `80s`, `90s`, `00s`),
  `crt`/`bw` booleans and `default_view` (`magazine`, `grid`). Preferences are
  persisted in SQLite and the safe public profile projection. Existing
  device-local appearance controls are not overridden by this release.

Unknown fields, duplicate object keys/IDs/usernames, invalid types, malformed
PINs, invalid policies and archived ID reuse fail the whole update. No earlier
valid entry, channel designation or archive is partially applied.

Do not designate ToonWorld merely because it contains cartoons: its overnight
schedule includes adult content. Audit the full schedule, including timeshifts,
overnight blocks and special events, before adding any slug.

## Explicit sync and rollout

Use the service's OS user and environment, from the deployed checkout:

```bash
./.venv/bin/python -m tvguide.cli accounts list
./.venv/bin/python -m tvguide.cli accounts sync \
  --file /home/dev/.config/RetroGuide/accounts.json
```

The command prints only the revision and profile count, not PINs. Repeating an
unchanged sync preserves numeric IDs, PIN verifiers, sessions and history.
PIN changes, role changes, disable and archive revoke affected sessions.
Removing a kid-channel designation immediately removes that channel's permission.

For first adoption, review all existing profile IDs and prepare the **complete**
desired file before syncing: omitted database profiles will be archived. Deploy
the new viewer code before enabling JSON authority, or pause viewer writes during
the rollout, so an older process cannot change a PIN without updating this file.
No viewer-startup file watcher is installed. Explicit rollout sync is sufficient;
the separate operator process also performs sync before it begins serving.

Once JSON authority is enabled, legacy `accounts add/update/enable/disable/archive`
and `kids-channels add/remove` mutators fail with instructions to use the file/app.
Inventory/history commands still work. `accounts reset-pin ID` remains supported:
it records `null` in the same file and next enrollment records the new readable PIN.
Viewer PIN changes also update this file, not just the verifier in SQLite.

## Separate operator service

Register a distinct service name and loopback port using the deployment's normal
registry. Restrict its Tailscale service to operator identities **before exposing
it**. Regular family viewers are not implied administrators, even if they can
reach RetroGuide's normal viewer service. There is deliberately no extra app
password, viewer-role check or new sign-in workflow.

Start it with the assigned port and exact HTTPS origin:

```bash
./.venv/bin/python -m tvguide.account_admin \
  --bind 127.0.0.1 \
  --port "$ACCOUNT_ADMIN_PORT" \
  --origin "$ACCOUNT_ADMIN_ORIGIN" \
  --file /home/dev/.config/RetroGuide/accounts.json
```

`ACCOUNT_ADMIN_ORIGIN` is exactly `https://<separate-operator-tailnet-name>`,
with no trailing slash/path. Use a user/service environment matching the viewer
database. The listener rejects nonnumeric or nonloopback binds. Configure the
Tailscale HTTPS proxy to preserve that exact public `Host`; do not serve it below
a path on the viewer hostname. No forwarded-identity or forwarded-Host header is
trusted. HTTP origins are accepted only for numeric loopback testing.

The app shows current readable PINs, enabled state, avatars, roles, customization,
channel identifiers and explicit kids designations. Add/edit/remove changes are
staged until **Save and sync**. Removal archives on save. **Reload latest** loads
viewer PIN changes and discards stale staged edits after confirmation.

All responses are `no-store`, unframeable and same-origin; there is no CORS
permission. Requests must carry the exact configured Host. Writes additionally
require an exact Origin, a same-origin CSRF token, JSON content type and current
document etag/revision. A stale tab receives a conflict, not a lost update.
The CSRF token is not an operator credential; Tailscale's operator ACL is the
access boundary. The operator-only `/api/config` intentionally exposes PINs;
the separate viewer `/api/accounts` does not.

The parent deployment process owns service installation/restarts, naming, ACLs,
real profile provisioning and the returned hosted URL. This implementation does
not start or expose a production service.

## Consistency, retries and recovery

The JSON file is the administrative snapshot; SQLite remains the runtime store
for profiles, sessions, per-account playback data and retained history. One
database binds to one canonical resolved file path. Do not relocate that file by
changing `--file`; changing the source path requires an explicit migration.

All supported writes serialize via SQLite `BEGIN IMMEDIATE` and an advisory
`accounts.json.lock` sidecar, then use same-directory atomic replacement.
File edits should use the revision-aware app. For manual editing, pause the
operator process and viewer PIN writes (or acquire the same sidecar lock), edit
the latest revision, then run explicit sync before resuming writers. Do not use
an editor's stale buffer after another actor updates the file.
Release an externally acquired sidecar lock before invoking the CLI or accessing
SQLite; supported application writers always acquire the database lock first.

SQLite and the filesystem cannot commit together. The same SQLite transaction
that changes an account also records a pending complete JSON document. The
publisher atomically writes/fsyncs that document and clears the pending record.
This short-lived outbox also contains readable PINs by design; it is not exposed
through viewer APIs. If replacement fails, an error explicitly says the update
**committed, JSON publication pending**. The account change may already be active;
do not assume an HTTP error means it rolled back. Restore file access/free space,
then repeat sync, reload the operator app, or restart the operator process.
Pending publication is recovered **before** stale disk contents can be imported.

If a noncooperating editor changed the file while publication was pending,
recovery reports a conflict rather than overwriting either side silently.
Preserve the edited file separately; restore the exact previous base file,
then retry sync to publish the committed update. Reapply the intended external
changes to that newest document and sync again. The database retains
`pending_json` and `base_digest` in `account_config_state` for operator recovery.
Never delete that pending row as a shortcut: it could discard a viewer PIN change.

Keep consistent SQLite backups together with account-file backups. Archive
history is never hard-deleted by this feature. A code rollback must not discard
the new additive tables or run an older PIN writer against active JSON authority.

## Verification

`tests/test_account_file.py` covers whole-document validation, adoption, stable
IDs, history retention, role policy, idempotency, readable enrollment/PIN updates,
stale-file rejection, concurrent sync, failed publication and crash recovery.
`tests/test_account_admin.py` exercises the real disposable-data HTTP server,
CRUD/archive, two-editor conflicts, viewer-PIN conflicts, loopback restriction,
exact Host/Origin checks, CSRF, framing and request limits. No production
household PINs/accounts are stored in the repository or provisioned by tests.

The implementation gate passed **484 tests**, including **93 new account-file
and operator-app tests**, using the full parallel Python 3.12/offscreen command.
Both new Python modules measured **99% statement coverage**. Changed-file Ruff,
JavaScript syntax and diff-whitespace checks passed. Repository-wide Ruff retains
six pre-existing errors in untouched files (`enrich/llm.py`, `logsetup.py`,
`schedule/scheduler.py`, `ui/guide_view.py`, `ui/settings_dialog.py`).
Production Tailscale ACLs, HTTPS proxy behavior and browser form interactions
remain deployment acceptance checks; automated HTTP tests used disposable data.
