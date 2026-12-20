# Accounts and household viewing

RetroGuide has one shared television schedule and separate viewer profiles.
The local operator provisions accounts; viewers sign in with their own PIN.
There is no viewer-web signup or account administration, including for adult viewers.
The [local account file and separate operator app](account-file.md) provide
readable JSON administration through the separate Tailscale-identity-protected
W.A.R.D operator service.
This runbook accompanies the [multi-seat implementation plan](../plans/multi-seat-5693.plan.md).

## Authority and access

- **Local operator:** uses the host CLI and its database permissions to create
  and administer profiles, assign adult/kid roles, recover PIN access, archive
  profiles and designate kids channels. These are not browser permissions.
- **Adult viewer:** can watch all channels and catalog content, maintain personal
  progress/queues/saved lists, change their own PIN and review playback history,
  including kids and archived profiles.
- **Kid viewer:** can access only explicitly designated kids channels and exact
  episodes/films scheduled on those channels, with personal progress and queues.
  Other channels and their metadata are hidden and direct requests are denied
  by the server. A series on an allowed channel does not unlock every episode.

An adult profile does not grant filesystem access or the right to create,
rename, promote, disable, reset or archive another account. The Qt application
runs on the trusted local host; profile restrictions do not sandbox someone
who already has access to its database, configuration or media files.

Source: `tvguide/accounts.py`, `tvguide/stream/access.py`,
`tvguide/stream/server.py` (`do_GET`, `do_POST`, `_history`).

## Before first use

No accounts, PINs or kids-channel designations are created automatically.
Upgrading preserves the existing schedule and media catalog. Legacy global
resume positions and legacy queues remain unassigned; the first profile does
not inherit them. New profiles start with their own playback state.

Run operator commands from the checkout using the same operating-system user
and data directory as the running RetroGuide process:

```bash
cd /home/dev/Code/tvguide
./.venv/bin/python -m tvguide.cli accounts --help
./.venv/bin/python -m tvguide.cli accounts list
./.venv/bin/python -m tvguide.cli kids-channels list
```

The database path is derived from `platformdirs` for `RetroGuide` (normally
`~/.local/share/RetroGuide/retroguide.db` on Linux). `--config` selects a
configuration file, not a different database. If used, place it before the
subcommand:

```bash
./.venv/bin/python -m tvguide.cli --config /path/to/config.toml accounts list
```

Source: `tvguide/config.py` (`DATA_DIR`, `DB_PATH`), `tvguide/cli.py`
(`main`), `tvguide/db.py` (`init_db`).

## Create and maintain profiles

The recommended readable JSON workflow and separate operator CRUD app are in
the [account-file runbook](account-file.md). These legacy CLI mutators apply
only before a database adopts JSON authority; afterward edit the JSON or use
the operator app and sync. Listing/history and local PIN reset remain available.

The following are command examples, not accounts provisioned by this change.
Use actual intended display names and note the returned numeric `id`.

```bash
./.venv/bin/python -m tvguide.cli accounts add "Adult viewer" --role adult --avatar "📺"
./.venv/bin/python -m tvguide.cli accounts add "Kid viewer" --role kid --avatar "🚀"
./.venv/bin/python -m tvguide.cli accounts list
```

Both `--role` and `--avatar` are optional; the default role is `adult`.
Specify `--role kid` deliberately when provisioning a child. Names and avatar
values are display text, not login credentials. New profiles have no PIN
until the intended viewer completes first-login enrollment.

For the remaining examples, replace the illustrative ID:

```bash
ACCOUNT_ID=7
./.venv/bin/python -m tvguide.cli accounts update "$ACCOUNT_ID" --name "Updated viewer" --avatar "🌙"
./.venv/bin/python -m tvguide.cli accounts update "$ACCOUNT_ID" --role kid
./.venv/bin/python -m tvguide.cli accounts disable "$ACCOUNT_ID"
./.venv/bin/python -m tvguide.cli accounts enable "$ACCOUNT_ID"
```

Changing role revokes the profile's remembered sessions. Disabling also revokes
all sessions and removes the profile from the login picker. Re-enabling permits
a fresh login; old cookies do not become valid again. A disabled account keeps
its PIN unless explicitly reset or archived.

There is no CLI PIN argument. Readable PINs may be configured in the local
JSON file; a `null` PIN instead requires enrollment with the intended viewer:
an enabled profile awaiting setup can be claimed by whoever reaches its
first-login form; there is no separate activation invitation.

Source: `tvguide/cli.py` (`cmd_accounts`, `_account_parsers`);
`tvguide/accounts.py` (`create_account`, `update_account`, `set_enabled`).

## Designate kids channels

The designation list starts empty, which means kids have no permitted channels
or catalog media. This is intentional fail-closed behavior, not a broken guide.
No channel is inferred safe from its name, logo, genre or `kid` category.

Audit the complete intended channel schedule before designation: weekdays,
weekends, overnight blocks, special events and timeshift variants. In
particular, the shipped ToonWorld template has nighttime Adult Swim and
Graveyard Toons programming despite its `kid` category. Do not automatically
designate ToonWorld. This account feature does not rewrite or sanitize the
legacy shared schedule.

Use the channel's stable slug, not its display name. Slugs appear in channel
links such as `/c/<slug>` and in `tvguide/schedule/dayparts.py`; verify them
against the actual channel configuration and guide.

```bash
./.venv/bin/python -m tvguide.cli kids-channels list
AUDITED_SLUG="replace-with-audited-channel-slug"
./.venv/bin/python -m tvguide.cli kids-channels add "$AUDITED_SLUG"
./.venv/bin/python -m tvguide.cli kids-channels list
./.venv/bin/python -m tvguide.cli kids-channels remove "$AUDITED_SLUG"
```

Replace the placeholder before running the modifying commands. Designation
permits the entire channel, not only its daytime block. Timeshift slugs are
separate designations; do not assume permission follows the parent channel.
The CLI stores a designation, not a content-safety certification. Review it
again when programming rules or content change.

Kids' Binge catalog is restricted to exact media appearing in the stored
schedule on designated channels. Schedule rebuilds can therefore add or remove
kids VOD availability without changing the account. Selecting one scheduled
episode never grants access to all other episodes of its series.

Source: `tvguide/accounts.py` (`set_kids_channel`, `channel_allowed`);
`tvguide/stream/access.py` (`allowed_key`, `series_detail`);
`tvguide/schedule/dayparts.py` (`_TOON_WEEKDAY`, `_TOON_WEEKEND`, `CHANNELS`).

## Sign in, change PIN and switch

1. Open the desktop web guide, `/m` on a phone, or the native Qt application.
   The picker shows only enabled, non-archived profiles with configured avatars.
2. Select the intended profile. On first use, choose and confirm a 4–12 digit
   PIN. Subsequent sign-ins require that PIN; an unexpired remembered browser
   session remains signed in as described below.
3. The browser remembers the selected profile as a non-secret local hint.
   A successful browser login stores an opaque `HttpOnly` cookie, not the PIN.
   Its session expires 30 days after login; activity does not extend it.
   The native application remembers the selected profile but prompts for login
   again after restart.
4. Open the profile control to change your own PIN, using the current PIN and
   a confirmed new PIN. Changing it signs out every session for that profile.
5. Use **Switch profile / log out** on the web/mobile surface, or the native
   profile switch control. Switching stops playback and clears the previous
   viewer's private surface before another viewer signs in.

Never leave an adult session active on a shared device used by a child.
A remembered adult session still has adult access; selecting an avatar is
not an age check. Browser tabs on the same origin share the login cookie.
Logout and successful profile changes notify the other tabs to stop and clear
their old viewer state. Account-bound API headers also reject stale-tab progress
after a cookie switches to another account. Returning from a cached page or
resuming a background tab checks the current session again.

The PIN verifier uses salted PBKDF2-HMAC-SHA256 through Python's established
`hashlib` implementation. Authentication attempt budgets persist across server
restarts: currently five failures per account or twenty per client within a
15-minute window trigger a 15-minute lockout. A correct PIN does not bypass an
active lockout.

Source: `tvguide/accounts.py` (constants, `authenticate`, `change_pin`);
`tvguide/stream/server.py` (`_cookie_json`, `_login`);
`tvguide/stream/static/accounts.js`; `tvguide/ui/account_dialog.py`;
`tvguide/ui/mainwindow.py` (`_account_signed_in`, `_switch_account`).

## Recover access or archive a profile

Forgotten PIN recovery is a local operator action:

```bash
ACCOUNT_ID=7
./.venv/bin/python -m tvguide.cli accounts reset-pin "$ACCOUNT_ID"
```

Reset revokes the profile's sessions, clears its PIN verifier and account
attempt budget, and requires explicit PIN enrollment at the next login.
An independent client lockout may still be active. A disabled profile must
also be enabled before it can sign in. Arrange the intended viewer's next
setup; do not leave a reset adult profile unclaimed on a shared network.

To remove access permanently while preserving attribution:

```bash
./.venv/bin/python -m tvguide.cli accounts archive "$ACCOUNT_ID"
./.venv/bin/python -m tvguide.cli accounts list
./.venv/bin/python -m tvguide.cli accounts history "$ACCOUNT_ID" --limit 200
```

Archive is the account-delete behavior: it retains the profile's textual
identity, progress and history, marks it archived/disabled, clears credentials
and revokes every session. It does not keep copies of media, and it does not
delete or move library files. History text remains readable even if the
catalog entry or media later disappears. Archiving again is safe.

There is no normal unarchive command. Create a new profile if a replacement
is needed; it receives a new ID and does not inherit the archived history.
Use `disable` rather than `archive` for a temporary suspension.

Source: `tvguide/accounts.py` (`reset_pin`, `archive_account`, `_manageable`,
`history`).

## Review playback history

On desktop web/mobile, open the current profile control. Adult viewers can
choose a profile in the history selector, including kids and archived profiles.
Kids can review only their own history; they cannot request another profile's
history by changing a URL or request parameter.

The operator can also inspect textual history locally:

```bash
ACCOUNT_ID=7
./.venv/bin/python -m tvguide.cli accounts history "$ACCOUNT_ID"
./.venv/bin/python -m tvguide.cli accounts history "$ACCOUNT_ID" --limit 1000
./.venv/bin/python -m tvguide.cli accounts history "$ACCOUNT_ID" --limit 1000 --offset 1000
```

The CLI default limit is 200; accepted limits are 1–1000, with `--offset` for
older records. Web/mobile review offers **Older history** and uses a stable
record cursor, so new playback does not shift older pages during review.
Records include descriptive
title/episode text, channel where available, position/duration, timestamps
and event/evidence labels. Reports may reflect client checkpoints or media
served. Neither proves who was present or whether somebody watched.

Progress, watched marks, queues and saved lists belong to the signed-in profile,
not the physical device. Devices using that profile share its state. Accounts
with identically named saved lists remain separate. Legacy global records are
not retroactively assigned to any viewer.

Source: `tvguide/accounts.py` (`record_history`, `history`);
`tvguide/binge/account_playlist.py`; `tvguide/stream/server.py` (`_history`).

## Audio output and device limits

The web/mobile **audio output** dropdown selects a speaker device only when the
browser exposes output routing. This differs from choosing an audio language
track inside the media file. Compatible browsers use `setSinkId`; available
devices and labels depend on browser permissions, secure-context support and
device availability. An explicit “Choose / allow device…” action is offered
where `selectAudioOutput` exists. Microphone permission is not required merely
to offer output selection.

If output routing is unsupported, the control uses or reports system output;
it must not pretend to route audio. If a remembered device disappears, use
system output or choose an available device again. On iPhone/iPad and other
restricted browsers, use operating-system/native playback controls for route
selection, Bluetooth, AirPlay and volume. A web page cannot promise a list of
every hardware output. Native Qt output behavior is verified separately against
the installed libmpv runtime.

Source: `tvguide/stream/static/accounts.js` (`wireAudio`);
`tvguide/ui/player_panel.py`; `tvguide/player/mpvwidget.py`.

## Sessions, streaming and revocation

Authenticated API/page responses are private and non-cacheable. Media requires
a valid session and current permission; a cached transcode is not public.
On-demand media grants are bound to one login, so copying a VOD URL into another
profile or a fresh login does not transfer access. If the server restarts or
an in-memory grant expires, start playback again to obtain a new grant.
Live MP4 and HLS also carry an opaque login-bound media identity. The session
API supplies it to the player, and HLS playlists propagate it to segment URLs.
An old player's URL cannot start attributing history to a different profile
just because another tab changed the shared cookie. These values are not PINs
or raw session cookies and do not authenticate without the matching session.
Use the signed-in player rather than constructing bare live-media URLs.

HLS authorization runs on each playlist/segment request. Long-running MP4
streams recheck sessions and channel access periodically (currently about
every two seconds while the send loop makes progress). Logout, disable,
archive, PIN changes and role changes stop further authorized access; removing
a kids-channel designation removes permission for that channel and media
that is no longer allowed.

Revocation cannot retract bytes already delivered to a browser buffer,
downloaded file or external playback device. The client also stops playback
and clears media on logout/switch, but this is not a guarantee of instantaneous
remote erasure.

The cookie uses `HttpOnly`, `SameSite=Lax` and 30-day expiry. The server adds
`Secure` when a trusted proxy forwards `X-Forwarded-Proto: https`; ensure the
proxy sets that header correctly. HTTP LAN access does not provide transport
encryption. Existing Tailscale/HTTPS hosting remains the deployment mechanism,
not a new account daemon. POST requests require JSON and reject a supplied
Origin whose authority differs from Host.

Source: `tvguide/stream/server.py` (`_StreamState.grant`, `_vod_file`, `_live`,
`_cookie_json`, `do_POST`).

## Watching inside LEGATE

LEGATE's `retroguide_watch` tool returns durable `/embed` viewing intent: a
title query, known movie/episode identifier, or series/season/episode selection.
It does not search the catalog, receive a PIN or start playback. The embedded
RetroGuide page checks the viewer's own session and presents only that
profile's permitted matches. Playback requires an explicit selection.

The configured HTTPS RetroGuide origin is exposed by LEGATE's authenticated
state endpoint and checked exactly before it creates a viewing iframe.
Closing a card unloads its player; reopening restores the intent, not a
previous authenticated stream. Browser cookie/framing restrictions may require
the card's **OPEN** action to sign in or watch outside the frame.

Source: `tvguide/stream/embed.py`, `tests/test_embed.py`; LEGATE `tools.py`
(`retroguide_watch`, `retroguide_origin`), `server.py` (`/api/state`) and
`static/app.js` (`retroguideIntent`, `retroguideBody`).

## Troubleshooting and verification

- **No profiles in the picker:** use `accounts list` under the service's OS
  user; check enabled/archive state. There is deliberately no default account.
- **Kid sees an empty guide/catalog:** check `kids-channels list`, then audit
  a channel before adding it. Do not solve this by trusting category labels.
- **A browser remembers the wrong avatar:** select the correct configured
  profile. The selection hint does not authenticate it.
- **PIN works on one device but not another:** check lockout state, selected
  profile and whether a role change, reset, expiry or archive revoked access.
- **Old saved queue or resume mark is missing:** verify the selected profile.
  Legacy global data was retained but was not automatically imported.
- **Old VOD link fails after switching/restart:** start playback from the
  authorized guide/catalog again. Grants are intentionally login-bound.
- **Audio device unavailable:** choose system output and inspect browser/device
  permissions; use native device routing when the browser lacks support.

Before upgrading or rolling back, keep a consistent SQLite backup using the
normal deployment backup procedure. Do not copy only a live database's main
file while ignoring WAL state. Rolling back to an older anonymous stream server
can bypass account controls; remove network exposure until the account-aware
version is restored. Do not drop retained account/history tables to roll back.

CLI help was inspected against `tvguide/cli.py` without creating production
accounts, PINs or designations. The [implementation plan](../plans/multi-seat-5693.plan.md)
records final acceptance: 391 RetroGuide tests passed, including 39 native
account tests and 64 playback race scenarios, plus disposable-data Chromium
desktop, mobile HLS and embedded playback checks. LEGATE's integration passed
429 Python tests, 133 subtests and 72 JavaScript tests.

The implementation is review-ready, not deployed. Physical speaker routing,
Safari/iOS, GPU/libmpv rendering and deployed HTTPS cross-origin cookie/iframe
behavior were not certified by these checks. Production account provisioning,
database migration and service restarts were not performed.
