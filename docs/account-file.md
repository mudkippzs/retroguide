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

W.A.R.D (Watcher Account Registry Desk) is RetroGuide's separate operator
service at **https://ward.tail6c6b32.ts.net**, proxying to **127.0.0.1:8724**.
Its unit explicitly requires the Tailscale login `mudkippzs@gmail.com` on
**every route**, including the page, assets and configuration API. A distinct
tailnet name alone does not restrict access: the existing wildcard tailnet
network grants remain unchanged. Other family viewers, anonymous requests and
tagged requesting devices without a user identity receive `403`.

The existing Tailscale login supplies identity; there is no extra app password,
sign-in form or viewer-role check. An adult viewer session does not grant
operator access. Omit `--operator-login` only for local loopback development,
never from the production unit.

The production entrypoint is:

```bash
/usr/bin/python3.14 -m tvguide.account_admin \
  --port 8724 \
  --origin https://ward.tail6c6b32.ts.net \
  --file /home/dev/.config/RetroGuide/accounts.json \
  --operator-login mudkippzs@gmail.com
```

The [system unit](../deploy/retroguide-accounts.service) runs as `dev:dev` in
`/home/dev/Code/tvguide`, using the same Python 3.14 interpreter and `PYTHONPATH`
as `retroguide.service`. The listener defaults to loopback and rejects nonnumeric
or nonloopback binds. The origin has no trailing slash/path. Tailscale Serve must
preserve the exact public `Host` and proxy directly to this listener; do not put
another untrusted proxy between Serve and W.A.R.D or mount it on the viewer host.
HTTP origins are accepted only for numeric loopback testing.

### Tailscale Serve trust contract

[Serve's identity-header documentation](https://tailscale.com/kb/1312/serve#identity-headers)
states that Serve removes incoming `Tailscale-User-Login`, `Tailscale-User-Name`
and `Tailscale-User-Profile-Pic` headers to prevent spoofing, then supplies the
requesting Tailscale user's identity to the local HTTP backend. Tagged
**requesting devices** have no user headers; the service-host device being
tagged is normal and does not make an ordinary user's request tagged.
[Tailscale Services layer-7 endpoints](https://tailscale.com/kb/1552/tailscale-services)
explicitly support injecting authentication headers for HTTP/HTTPS proxy
endpoints. Use the existing service registry/publication workflow for the
`svc:ward` HTTPS layer-7 endpoint, targeting `http://127.0.0.1:8724`.
Do not use raw TCP forwarding, TUN forwarding or Funnel for this service.

The application accepts exactly one `Tailscale-User-Login` header matching the
configured login, with no case folding or comma-list parsing. Missing, duplicate
or unapproved values are denied before HTTP method/route dispatch.
`X-Forwarded-User`, `X-Forwarded-Email`, `X-Auth-Request-Email`, display names,
viewer cookies and forwarded Host values are not identity alternatives.
This header is trusted **only on the direct Serve-to-loopback upstream**; the
application does not independently authenticate arbitrary header assertions.
Local OS users/processes can supply the header directly and are already inside
the local administration boundary. Remote clients cannot obtain operator access
by forging it through Serve because Serve replaces their supplied value.

### Install and verify

After deploying the committed code and preparing/syncing the actual account
file, install the unit from the deployed checkout:

```bash
cd /home/dev/Code/tvguide
sudo install -m 0644 deploy/retroguide-accounts.service \
  /etc/systemd/system/retroguide-accounts.service
sudo systemctl daemon-reload
sudo systemctl enable --now retroguide-accounts.service
```

For an already installed unit after an update, use
`sudo systemctl restart retroguide-accounts.service`. Register/publish W.A.R.D
through the normal service registry without replacing any global tailnet policy
or changing existing family/viewer routes.

A direct loopback probe without identity must return `403`:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  -H 'Host: ward.tail6c6b32.ts.net' \
  http://127.0.0.1:8724/api/config
```

A trusted local operator probe supplies the header and should return `200`
without printing the readable account document:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  -H 'Host: ward.tail6c6b32.ts.net' \
  -H 'Tailscale-User-Login: mudkippzs@gmail.com' \
  http://127.0.0.1:8724/api/config
```

Verify **https://ward.tail6c6b32.ts.net** from a user-owned, untagged Tailscale
client signed in as the configured operator. Other users and tagged clients
must get `403`, including when sending a forged operator header. A remote
operator failure with no header should be investigated as a Serve/proxy identity
problem, not worked around by removing `--operator-login`. These checks validate
the deployed Serve path; a forged local probe alone cannot certify it.

The app shows current readable PINs, enabled state, avatars, roles, customization,
channel identifiers and explicit kids designations. Add/edit/remove changes are
staged until **Save and sync**. Removal archives on save. **Reload latest** loads
viewer PIN changes and discards stale staged edits after confirmation.

All responses are `no-store`, unframeable and same-origin; there is no CORS
permission. Requests must carry the exact configured Host. Writes additionally
require an exact Origin, a same-origin CSRF token, JSON content type and current
document etag/revision. A stale tab receives a conflict, not a lost update.
The CSRF token is not an operator credential; the exact Tailscale Serve operator
identity check is the application access boundary. The operator-only `/api/config` intentionally exposes PINs;
the separate viewer `/api/accounts` does not.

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
exact Host/Origin checks, Serve identity checks on every route/method, CSRF,
framing and request limits. No production
household PINs/accounts are stored in the repository or provisioned by tests.

The implementation gate passed **538 tests**, including **147 account-file
and operator-app tests**, using the full parallel Python 3.12/offscreen command.
Statement coverage measured **99%** for `account_file.py` and **98%** for
`account_admin.py`. Changed-file Ruff, JavaScript syntax, systemd unit validation
and diff-whitespace checks passed. Repository-wide Ruff retains
six pre-existing errors in untouched files (`enrich/llm.py`, `logsetup.py`,
`schedule/scheduler.py`, `ui/guide_view.py`, `ui/settings_dialog.py`).
Production Serve identity forwarding, HTTPS proxy behavior and browser form interactions
remain deployment acceptance checks; automated HTTP tests used disposable data.
