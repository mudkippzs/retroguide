---
name: RetroGuide multi-seat accounts and playback
overview: Integrate locally administered viewer profiles, server-enforced kids channel access, isolated playback state and textual history into the existing shared RetroGuide schedule and clients.
compass_phase: final
compass_tier: full
todos:
  - id: identity
    content: Add additive account storage, PIN authentication, sessions and local administration.
    status: completed
  - id: authorization
    content: Enforce channel and episode-specific media policy across every server route.
    status: completed
  - id: playback
    content: Isolate queues, saved lists, progress and playback observations by account.
    status: completed
  - id: clients
    content: Integrate picker, own-PIN controls, switching, history and audio output controls.
    status: completed
  - id: verification
    content: Record full-suite results and browser, mobile and Qt acceptance evidence.
    status: completed
isProject: false
---

# RetroGuide multi-seat implementation plan

Status: implemented and verified for review; not deployed.
Decision record for [epic 5693](http://10.53.1.90:7485/projects/24/issues/5693).
Source inspection: 2026-12-20. The approved target and implementation contract
supplied with this assignment govern unresolved implementation details.

## RECON

### System context brief

- RetroGuide already has one catalog, one channel lineup and a persisted program
  schedule. Account support must wrap those existing objects rather than rebuild
  a different television service for each viewer. Evidence:
  `tvguide/db.py` (`channels`, `programs` and additive account schema);
  `tvguide/schedule/scheduler.py` (`Scheduler.build`);
  `README.md` (“How it fits together”).
- The existing stream handler owns browser pages, the mobile page, catalog and
  queue APIs, live MP4, HLS and cached on-demand playback. It is the common
  network enforcement point, not just a page renderer. Evidence:
  `tvguide/stream/server.py` (`Handler.do_GET`, `Handler.do_POST`,
  `_live`, `_hls_segment`, `_vod_file`).
- Channel category is presentation metadata, not an adequate child-safety rule.
  ToonWorld is labeled `kid` while its weekday and weekend templates include
  Adult Swim and Graveyard Toons. Evidence:
  `tvguide/schedule/dayparts.py:64` onward and
  `tvguide/schedule/dayparts.py:279` onward. Explicit designation must therefore
  begin empty, with the entire channel audited by the local operator.
- Legacy progress is keyed by media alone and legacy playlists have global
  names. Existing data cannot truthfully be attributed to a newly created
  viewer. Evidence: `tvguide/db.py:152` onward (`watch_positions`);
  `tvguide/binge/playlist.py`; new isolation adapter
  `tvguide/binge/account_playlist.py` (`_prefix`, `ensure_queue`, `list_saved`).
- The account worker has implemented a local-only administration parser.
  Observed help output exposes `accounts` actions `list`, `add`, `update`,
  `enable`, `disable`, `archive`, `reset-pin`, `history`, plus `kids-channels`
  actions `list`, `add`, `remove`. Evidence: `tvguide/cli.py:150` onward and
  successful `./.venv/bin/python -m tvguide.cli accounts --help` /
  `kids-channels --help` inspection. No command was used to provision a viewer.

This is an integrated feature of the existing project and stream process.
The existing parent epic and child issues track implementation and integration.
There is no new daemon, hosted application, port, identity provider or service
codename to register. Repository documentation remains the source of truth.

## FRAME

### Problem statement

A shared household television service needs separate viewer identity and
playback state without allowing children to discover or fetch unapproved
channels, changing the shared broadcast schedule, or turning the viewer
website into an account administration console.

The root causes are shared mutable progress and queue state, browser access
that previously assumed network reachability implied permission, and channel
categories that do not describe the complete programming day. Merely adding
avatars would leave all three problems intact. Existing remembered channel
preferences are similarly not authorization; a stale local preference must
never reopen a channel denied by the current account policy.

### Constraints and authority

Only the local operator, using filesystem/CLI access on the host, creates,
renames, assigns roles, enables, disables, resets or archives accounts and
designates kids channels. An adult viewer is not an administrator. Neither
adult nor kid gets web signup, role editing, account creation or a web
administration endpoint. Viewer first-use PIN setup applies only to an
already-provisioned profile and must not be described as registration.

The operator-approved target is already authorized for implementation.
This plan records FRAME, TARGET and APPROACH decisions rather than introducing
another human gate. Implementation, regression testing, publishing commits and
tracker updates proceed under the existing authorization. Deployment and
provisioning real household profiles are separate release actions.

## TARGET

### End-state comparison

Scores below run from 1 to 5; higher is better. “Change economy” means less
implementation burden and “cohesion” means lower silo risk. These are design
judgments, not measured performance results.

1. **Shared anonymous television:** scalability 4, modularity 3, design fit 2,
   change economy 5, cohesion 4. It preserves current operation but cannot
   provide attribution, private progress or meaningful kids restrictions.
2. **Cosmetic profile switching:** scalability 4, modularity 3, design fit 3,
   change economy 4, cohesion 3. It improves recognition but direct API and
   media access remain unrestricted. It fails the required safety boundary.
3. **Integrated, locally administered seats — selected:** scalability 4,
   modularity 4, design fit 5, change economy 3, cohesion 5. All clients share
   catalog and schedules while authenticated seats receive only permitted
   content and maintain their own playback state.
4. **Independent service per viewer:** scalability 2, modularity 2, design fit 3,
   change economy 1, cohesion 1. Separate scheduling and transcode processes
   would fragment the experience and operational ownership without satisfying
   the requirement for one shared broadcast.

### Required outcomes

Adults can access all available channels and catalog content. Kids see only
explicitly designated channels; other channels, programs, logos and media
responses are absent or denied server-side. The same program remains on at
the same time for everyone allowed to see it. No schedule is personalized,
rewritten or regenerated merely because an account is created or selected.

Each viewer has separate resume positions, watched state, queue and saved
lists. The picker presents configured names and avatars, remembers the selected
profile without remembering its PIN, and supports first-use PIN enrollment,
normal login, own-PIN change, logout and switching. Adults can review kids'
textual playback history. Archive removes access while preserving historical
attribution. Audio output uses a real device dropdown where the runtime
supports routing, with an honest system-output fallback where it does not.

## APPROACH

### Structural approaches considered

**Client filters alone — rejected.** Hiding adult rows in web, mobile and Qt
would be a small initial change but every direct channel URL, catalog lookup,
cached VOD segment and saved playlist could bypass it. Duplicated policy
implementations would drift. Client filtering remains useful for presentation,
but never grants permission.

**Public signup or browser account administration — rejected.** An integrated
web account console would widen the API and recovery surface, require a second
administrative role, and contradict the operator-only decision. Even an adult
session must not create another account or grant access to a channel.

**Integrated identity and shared policy — selected.** Keep account data in the
existing SQLite database and authentication in the existing stream handler.
Use `accounts.py` for identity and lifecycle operations,
`stream/access.py` for reusable content policy, and
`binge/account_playlist.py` for account namespaces over existing playlist
storage. Qt uses the same account and content-policy helpers, while the
network server independently checks every protected request. This preserves
existing encoding and scheduling machinery.

An external identity provider or separate authorization service is not needed
for this local profile/PIN model. Such a service would introduce deployment,
availability and credential-integration dependencies while leaving media-route
authorization inside RetroGuide necessary.

## DRAFT

### Architecture overview and system position

The existing pipeline still scans and probes files, enriches metadata and
builds the shared `programs` schedule. A viewer chooses a local profile and
authenticates through the existing process. The resulting session resolves
to an active account; account role plus the explicit kids-channel designation
controls catalog, schedule and playback access. Only then may the existing
live or VOD encoding machinery serve media. Account-scoped playback reports
flow back to the same database.

The network browser is not trusted with account authority, content policy,
media paths or stream-cache identifiers. Identity comes from the session,
not a client-selected `account_id` attached to a progress or queue mutation.
History review is the explicit exception where an adult may select another
profile to read, not mutate, its historical records.

### Data model and migration

`accounts` stores stable IDs, display names, avatars, `adult`/`kid` role,
enabled state, creation/archive timestamps and the PIN verifier.
`account_sessions` stores session digests and fixed expiry timestamps.
`account_auth_attempts` persists independent account and client attempt
budgets. `kids_channels` contains operator-selected channel slugs.
`account_watch_positions` keys resume state by account and media key.
`watch_history` stores textual title, episode subtitle, channel, reported
position/duration, event/evidence labels and timestamps, keyed to the account
and playback observation. See `tvguide/db.py:161` onward.

PINs are 4–12 digits and use the established
`hashlib.pbkdf2_hmac("sha256", ...)` primitive with independent random salts;
the application does not implement its own password-hashing algorithm.
Opaque random session tokens have a fixed 30-day server lifetime; only
their SHA-256 digests are retained in the session table.
See `tvguide/accounts.py` (`_pin`, `_hash_pin`, `authenticate`,
`session_account`). PINs must not enter command arguments, retained browser
storage, history, logs or documentation examples.

Initialization is additive and idempotent. It creates no profile, PIN or
kids-channel designation. The existing global `watch_positions` and legacy
queues remain unassigned and unchanged; they are not silently copied into
the first adult or kid account. Namespaced queues reserve internal account
prefixes and separate saved-name encoding from queue names. Preserve
transactions around queue replacement so a failed load cannot empty the
previous queue.

### Account lifecycle and viewer interfaces

The CLI is the sole account administration interface. Its concrete command
syntax and recovery procedures live in [the account runbook](../docs/accounts.md).
New profiles await explicit first-login PIN enrollment. The local operator
must arrange the intended viewer's initial setup; an unclaimed profile is
not an invitation system with a separate activation secret.

The network contracts are:

- `GET /api/accounts` returns enabled, non-archived, secret-free picker data;
  `GET /api/session` reports the current session's public profile or no account.
- `POST /api/login` accepts `account_id`, `pin`, and explicit `setup` for
  initial enrollment. Successful switching revokes the browser's prior login.
- `POST /api/logout` revokes the current login and expires its cookie.
  `POST /api/pin` verifies `old_pin`, accepts `new_pin`, revokes all that
  profile's sessions, and returns the viewer to login.
- `GET /api/history` defaults to the current account; another `account_id`
  requires an adult. `GET /api/history/accounts` is adult-only and includes
  disabled/archived profiles for retrospective review.
- Existing schedule, catalog, queue, watch, VOD and media routes require
  authentication and the applicable content policy. No account-management
  mutation routes are added.

The session cookie is `retro_session`, `HttpOnly`, `SameSite=Lax`, path `/`,
with 30-day `Max-Age`; forwarded HTTPS adds `Secure`. The proxy must supply
trusted HTTPS forwarding metadata. POSTs use JSON and reject an Origin
whose authority differs from the request Host. Public exceptions are limited
to login discovery/session bootstrap, health and required static/PWA assets,
not catalog or media. Private responses use no-store caching policy.
See `tvguide/stream/server.py` (`_cookie_json`, `do_GET`, `do_POST`).

### Authorization and stream grants

Adult access is all existing content; kid access is an explicit allowlist
whose empty state denies every channel. Channel branding, category, hidden
preferences and title genre never confer permission. A permitted series
does not authorize every episode. Kids VOD/catalog keys must correspond to
that exact episode or film in the current stored schedule on a designated
channel. Empty seasons/series disappear from results; autoplay and queue
expansion apply the same restriction. See `tvguide/stream/access.py`.

All channel APIs, deep links, logos, live playlists/segments, program lookups,
VOD status/playlists/segments/subtitles and progress endpoints enforce access.
Denied content should not reveal its title through a different metadata route.
Shared transcoded bytes remain an internal optimization: browser VOD URLs
contain a random grant bound to both account and login, not a reusable raw
cache key. Every grant request rechecks the current session and policy.

HLS reauthorizes each request. Continuous live MP4 has no next segment request,
so its send loop periodically rechecks identity and channel permission.
This bounds continued server transmission after revocation but cannot recall
bytes already buffered, downloaded or displayed by a client. Do not promise
instant removal from a browser buffer or remote playback device.

### Archive and history semantics

Disable revokes all current sessions; enable does not resurrect those sessions.
Role changes revoke sessions. Reset clears the verifier and sessions and
reopens explicit PIN enrollment. Archive is idempotent soft deletion: retain
the account identity, resume state and textual history, clear credentials,
disable login and revoke every session. Normal management cannot re-enable
an archived account. A replacement profile gets a new ID rather than inheriting
the old viewer's history.

Archive preserves database text rows, not copies of videos, audio, thumbnails
or a personal media archive. History survives catalog churn because retained
title/subtitle text is not dependent on a media foreign key. Its evidence is
reported playback or media delivery, never proof that a particular person
watched a screen. Repeated checkpoints coalesce by account/playback/media key
without conflating separate sessions.

### UI contract and design system

Desktop web, mobile and Qt reuse the existing theme/token sources rather than
introduce an unrelated account application. Interactive controls have meaningful
labels and tooltips, visible keyboard focus and textual loading/error/empty
states. Picker state distinguishes PIN enrollment from ordinary authentication.
The selected profile hint is not a credential. Switching must stop current
media, clear private rendered content and account-scoped state, then show
the picker; late requests must not populate the new viewer's UI.

The profile/history surface distinguishes active, disabled and archived rows.
Adults can review kids history without gaining account-administration controls.
Audio output is a real selector, separate from media audio-track selection:
browser routing uses supported output APIs and explicit permission actions;
unsupported browsers retain system/native output. No microphone permission is
needed merely to display the dropdown. Qt uses its media runtime's devices.

IRON SIGHT acceptance applies to the actual surfaces: reuse tokens/fonts,
preserve readable panels, bind pending indicators to real work, and apply the
Fuidgetry Detector and Three-Axis assessment. Profile, PIN, history and device
controls each enable a concrete decision and have signed-out/signed-in,
loading/ready or unavailable/available modes. This specification is not a
claim that the UI gates have already passed.

### Integration map and file inventory

The intended integration inventory is:

- `tvguide/db.py`: additive identity, sessions, allowlist, resume and history
  schema; preserve catalog, programs and legacy global data.
- `tvguide/accounts.py`: lifecycle, public profile projection, PIN/session
  handling, throttling, channel designations and account playback records.
- `tvguide/cli.py`: operator-only `accounts` and `kids-channels` commands.
- `tvguide/stream/access.py`: shared channel, exact-media and catalog policy.
- `tvguide/binge/account_playlist.py`: isolated queues and saved names using
  existing playlist operations; `tvguide/binge/playlist.py` remains the
  legacy/local storage primitive, not a viewer authorization boundary.
- `tvguide/stream/server.py`: protected routing, cookies, same-origin POSTs,
  isolated playback APIs, adult history review, VOD grants and stream rechecks.
  `tvguide/stream/hls.py` carries live HLS/media-delivery integration; it must
  not create an alternate unauthenticated route around the handler.
- `tvguide/stream/accounts_ui.py` and `tvguide/stream/static/accounts.js`:
  shared picker, account chrome, own-PIN controls, history and browser output
  selection; `tvguide/stream/web.py` and `mobile.py` integrate this behavior.
- `tvguide/ui/account_dialog.py`, `mainwindow.py` and `player_panel.py`:
  native authentication, switching, account-isolated state and output controls.
  Existing `tvguide/ui/theme.py`, `tvguide/stream/tokens.py` and
  `tvguide/player/mpvwidget.py` are the theme/device integration touchpoints.
- `tests/test_accounts.py`, `test_account_playlist.py`,
  `test_account_api.py`, `test_stream_api.py`, `test_web_pages.py` and
  `test_qt_accounts.py`: lifecycle, migration, isolation, route denials,
  native switching and rendering regressions.
- `plans/multi-seat-5693.plan.md`, `docs/accounts.md`, `README.md`:
  design record, operator runbook and user entry points.

The scheduler/daypart definitions and existing hosting units are compatibility
boundaries, not targets for account-driven replacement. This inventory records
integration responsibilities, not a claim that every touchpoint requires an edit.

## STRESS

### Adversarial review and refinements

**Purpose and silo check.** Separate seats matter only if restrictions survive
direct requests and playback state does not bleed. Resolve this by sharing
policy helpers across native/network clients and keeping the network server
authoritative. Do not add a separate identity daemon or duplicate schedules.

**Downstream effects.** Designating a mixed channel would authorize its nighttime
programs as well as daytime cartoons. Resolve with an empty default and an
operator audit of the full week, overnight blocks, special events and timeshift
channels. This feature does not silently sanitize legacy programs.

**Scale.** Exact-media filtering can repeatedly traverse catalog episodes.
Session and history indexes bound common lookups; catalog-policy queries should
be measured if household load or library size increases substantially. Optimize
with joins/batching only while preserving exact episode checks; never cache a
role decision beyond revocation. Retained history also grows over time; no
automatic purge policy is introduced by this epic.

**Failures and partial writes.** Concurrent first enrollment must have one
winner. Session revocation and account changes must be atomic, as must saved
queue replacement. Persist attempt budgets across restarts. A transcode failure
or missing media must produce an honest unavailable state, not remove policy
checks or write a false successful viewing claim.

**API exposure.** Reusable cache IDs, raw title lookup and saved queue expansion
are secondary disclosure paths. Bind grants to one login, revalidate content
on fetch, derive write ownership from authentication, and filter metadata before
serializing. Adult history access is explicit read permission, not an admin role.

**Lifecycle and security.** Re-enabling a disabled profile must not revive an old
cookie. Reset and PIN change invalidate every remembered session. A pending
profile can be claimed during first enrollment; local provisioning and intended
viewer enrollment are part of the operator workflow, not public signup.
Network reachability alone never permits content playback.

**Reversibility.** Additive tables preserve old data and schedules, but running
an older server can restore anonymous access. A rollback must remove network
exposure until the access-controlled version is restored; leaving new tables
in place is safer than dropping attributed history. Use a consistent SQLite
backup rather than copying only the main file during active WAL writes.

**Design and naming.** Account controls reuse the existing application identity
and themes; no new service name is required. Device routing can fail independently
of playback, so show the actual system fallback rather than a pretend selected
speaker. Final accessibility, token and native-runtime checks remain integration
verification work, not assumed results.

## FINAL

### Scope boundaries

Included: locally provisioned accounts, viewer PINs, expiring sessions, explicit
kids-channel access, exact-media catalog restrictions, isolated queues/progress,
adult history review, archival attribution, client switching and device selectors.
Excluded: public signup, adult web administration, personalized schedules,
automatic content ratings, automatic account creation, media retention on
archive, external identity infrastructure and a new daemon/service.

### Risk register

- **High — mixed channel designation:** an approved slug authorizes overnight
  programs too. Keep the default empty; audit the complete channel and re-audit
  after programming changes. Do not repair this by silently altering schedules.
- **High — alternate-route disclosure:** a hidden listing alone leaves direct
  media and metadata paths exposed. Enforce shared server policy and test the
  full live/VOD/catalog/queue surface under denied sessions.
- **High — shared-device identity:** an active adult cookie remains adult,
  and a pending adult profile can be claimed during first enrollment. Explain
  switching and intended-viewer setup; do not imply an avatar is authentication.
- **Medium — delayed revocation:** network writes can stall and clients buffer
  media. Recheck long streams and each HLS request; explicitly exclude already
  delivered bytes from any immediate-revocation promise.
- **Medium — attribution loss on rollback:** legacy code can bypass new access
  gates or confuse unassigned data with account data. Preserve additive tables
  and consistent backups; do not expose an older anonymous server.
- **Medium — client/device variation:** browser routing permissions and native
  runtime behavior differ. Test real capabilities and present system output
  when routing is unavailable rather than displaying a false selection.

### Dependency-ordered implementation

1. Land additive schema and account/session primitives with migration and
   transaction tests. Implement local CLI recovery before requiring login.
2. Add shared content policy and playlist namespaces. Test legacy preservation,
   same-name saved lists and exact-episode filtering before exposing them.
3. Protect server routes and grants, then verify every media/metadata path,
   history read boundary and account-owned write under adult and kid sessions.
4. Integrate web/mobile/Qt picker and switching after the identity contract is
   stable. Add own-PIN flow, history review and runtime-capable output selection.
5. Reconcile documentation with actual CLI/API behavior, run full parallel
   regression coverage and perform browser/mobile/native acceptance checks.
   The parent agent records final evidence and decides release readiness.

These are work packages under the supplied epic, not newly created tracker
children. No issue IDs or completion states are invented by this document.

### Verification and acceptance

Test migration from a populated legacy database twice, asserting unchanged
programs, global resume and global playlists, and no seeded accounts or allowed
channels. Test first enrollment races, normal login, invalid PINs, persistent
throttling, expiry, logout, reset, change, role changes, disable/enable and archive.
Archive checks must include preserved textual attribution and rejected old tokens.

Exercise two adults and two kids against separate queue names, identical saved
names, resume keys and history. Deny cross-account mutations. Ensure adults can
review kids and archived history while kids cannot select another account's
records. Label playback observations truthfully.

For kids, test empty allowlists and deliberate designation, hidden grid/channel
metadata, direct program/catalog/season lookups, channel logos, live MP4/HLS,
cached VOD manifests/segments/subtitles/status, queue expansion and next episode.
Schedule one episode but not its sibling and assert only the scheduled episode
is authorized. Revoke during MP4 and HLS playback, after cache warmup and after
an account switch. Old grants must fail even for a fresh login to the same account.

Verify no-store responses, cookie flags under HTTP/forwarded HTTPS, cross-origin
POST rejection, stale selection preferences, cross-tab switch behavior and late
responses. On web/mobile/Qt, verify empty picker, PIN setup/change, logout,
disabled profiles, responsive/focus behavior and output-device fallback. Existing
schedule, transcoding and pipeline tests remain part of the regression suite.

Final integration evidence, 2026-12-20:

- RetroGuide: **391 passed**, no skips, using Python 3.12, pinned requirements,
  offscreen Qt, four pytest workers and a 45-second per-test timeout. The
  39 native account tests use an offscreen/fake-video boundary; actual GPU/
  libmpv rendering is not certified by them.
- Changed Python files pass Ruff; `accounts.js` passes Node syntax checks;
  the patch has no whitespace errors or unresolved conflicts. Six pre-existing
  whole-repository lint diagnostics in unrelated files were left unchanged.
- Chromium with generated media and disposable profiles verified child-only
  channels and episodes, actual desktop playback, START then LIVE without
  snapback, embedded explicit VOD playback, adult access/history review and
  immediate cross-tab logout clearing both players. The mobile HLS path also
  played with login-bound playlist/segment URLs; internal seeks after playback
  did not enter timeshift, and START then LIVE stayed live and advanced.
- Browser acceptance caught late HLS seeking beyond initial metadata events.
  Native-control gesture gating now distinguishes viewer seeking from decoder/
  latency correction; 64 real-function Node race scenarios cover both layouts
  and native/hls.js attachment. Explicit START and real pause remain supported.
- Audio-device selection was exercised using enumerated synthetic USB/HDMI
  outputs and a `setSinkId` spy, including unplug fallback. Physical speaker
  routing, Safari/iOS, GPU rendering and deployed HTTPS cross-origin cookie/
  iframe behavior remain platform acceptance, not claimed certifications.
- LEGATE integration: **429 Python tests and 133 subtests passed**, plus
  **72 JavaScript tests**, in isolated data directories; configured-origin HTTP
  contracts, trusted cards and close-to-stop behavior are included.

The profile/history/PIN/device controls reuse existing color/font tokens,
provide scope tooltips and expose actual loading/unavailable/ready states.
Fuidgetry checks: each control supports a concrete profile, history or routing
decision and changes with role/session/device state. Three-axis assessment:
Sci 3, Fi 3, Interfaces 4 — 10/12. No decorative animation or new font was added.

CLI help was inspected without provisioning production accounts or PINs.
All browser media/accounts were disposable. Production databases, channel
designations and service units were not migrated, provisioned or restarted.
Release ordering: expose RetroGuide's `/embed` before enabling LEGATE viewing
cards. Local profile provisioning is required for viewers to sign in.

## Decision log

- Retain one shared schedule: identity changes access and personal state, not
  the program clock or legacy series scheduling cursors.
- Keep account administration local-only: adult viewer rights do not imply
  operator authority, and first-use PIN setup is not web signup.
- Start kids designations empty: legacy category labels demonstrably include
  mixed nighttime programming and cannot be trusted as an allowlist.
- Authorize exact scheduled media for kids: series membership alone would
  expose unscheduled sibling episodes.
- Preserve legacy global state unassigned: attribution cannot be inferred
  retroactively and must not be invented.
- Archive text, revoke credentials: historical identity survives without
  retaining media or granting continued access.
- Bind cached media grants to a login and recheck long streams: shared
  transcoding must not become shared authorization.
- Document platform limits: revocation cannot recall delivered browser bytes,
  and browser output routing is capability/permission dependent.
- Continue implementation under existing approval: no new human gate is
  introduced by this plan.
