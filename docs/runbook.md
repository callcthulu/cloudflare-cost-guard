# Operations and rollout

For first installation use [getting started](getting-started.md). Commands here
use Bash on Linux. `sudo` marks administrator operations. Installed CLI commands
run as `cloudflare-cost-guard` from `/opt/cloudflare-cost-guard`; running them as
root can create incorrectly owned state. This runbook does not grant provider-action approval. An explicitly armed
`enforce` configuration can perform its approved action during `run`; see
[automatic cutoff](automatic-cutoff.md) before arming it.

Define this helper in your ordinary login-user Bash shell before CLI examples:

```sh
cfguard() {
  sudo -u cloudflare-cost-guard sh -c 'cd /opt/cloudflare-cost-guard && exec /usr/bin/python3 -B -m cfguard "$@"' cfguard "$@"
}
```

It enters the mode-0750 installed directory **as the service user**. Do not add
your login user to the service group or weaken directory permissions. Redefine
the helper when opening a new shell.
## Notifications and scheduling

Initial probe needs no notification destination. Before scheduling, configure
owner-approved [native destinations](notifications.md): email, Telegram, Slack,
Discord or generic JSON receivers, in any combination. Each destination has its
own delivery status and retries. API/SMTP acceptance is separate from the owner
confirming actual receipt; timeouts can produce duplicates.

Use the [complete synthetic config](../config.notifications.example.json) as a
schema example and keep credentials in protected external files. Edit the protected
source JSON, never the hash-owned installed config. Follow
[configuration updates](#configuration-updates-upgrades-and-token-rotation) below:
stop scheduling, inspect pending deliveries, snapshot state, review `validate` and
`show-policy`, then use the managed installer. Explicitly restart after validation.
The [notification guide](notifications.md#changing-destinations-and-rotating-secrets)
explains recipient binding and cancellation of old pending deliveries.

Preview one target before sending anything:

```sh
cfguard test-notification --config /etc/cloudflare-cost-guard/config.json --target ops-slack
```

With explicit authorization for the selected destination, append `--send` to
send one synthetic message only. Repeat separately for each configured target and
have its owner confirm receipt. This command makes no Cloudflare calls, opens no
incident queue and never flushes backlog. Use the root-trusted source wrapper in
the notification guide to inspect root-only source configuration before installation.

Budget messages carry value, nullable hard limit, threshold, UTC guard period,
source quality and sanitized `resource_ref` context. Confirmed/blocked/uncertain
cutoff outcomes take priority over warnings and routine events among due deliveries;
backoff is still honored. `max_attempts` defaults to 3 (maximum 10) destination
deliveries across the entire run, not a separate quota for each target or event.
A failed destination does not erase another destination's success. Missing
credentials leave the affected delivery pending for later retry.

After approved installation, inspect collection and delivery separately:

```sh
cfguard run --config /etc/cloudflare-cost-guard/config.json
printf 'run exit: %s\n' "$?"
cfguard status --config /etc/cloudflare-cost-guard/config.json
```

An armed enforce run can execute a real cutoff; never use it as a notification test.

Have the owner approve an independently hosted check in an existing monitoring
system. It should detect absent runs, old `last_finished`, old
`last_collection_success`, unknown collection and growing pending notifications.
Choose thresholds with the five-minute cadence, 240-second maximum run and
660-second local heartbeat setting in mind. The optional
[`python -B -m cfguard.monitoring` sampler/watcher](monitoring.md) provides sanitized
evidence and an independently hosted check. Its templates are separate: the main
guard installer does not install, configure or enable external monitoring, and
existing installations are unchanged until it is explicitly set up. No public
health endpoint is provided. Do not expose SQLite, secret files or a raw private
status mapping. A local timer cannot alert if its host is down.

Only after explicit install, receiver and scheduling decisions:

```sh
sudo systemctl enable --now cloudflare-cost-guard.timer
sudo systemctl status cloudflare-cost-guard.timer cloudflare-cost-guard.service --no-pager
sudo systemctl list-timers cloudflare-cost-guard.timer --all --no-pager
sudo journalctl -u cloudflare-cost-guard.service --since '15 minutes ago' --no-pager
```

The unit uses `OnBootSec=1min`, `OnUnitActiveSec=5min`, `AccuracySec=5s`.
It is a monotonic five-minute interval based on service activation, not wall-clock
`:00/:05` scheduling or five minutes after completion. There is no persistent
catch-up configuration for downtime. systemd serializes this oneshot service;
a separate process lock also rejects overlapping CLI runs. A long service run or
stopped host cannot be treated as continuous coverage.

Verify **two actual scheduled processes** (not just an enabled timer), actual
alert receipt and a **24-hour** source-availability/freshness record. Record each
account's denied/unknown endpoints and data timestamps. Do not claim zero spend,
full coverage or enforcement readiness from an enabled timer, HTTP 2xx, offline
tests or these observe gates. Nonzero incident exits can mark the service failed;
the timer continues scheduling. See [troubleshooting](troubleshooting.md).

### Production observe checks

Use the scheduled JSON reports and completion check to assess liveness. Check
each account's `coverage` separately. A known `billing_account_coverage: unavailable`
with `billing_info: parsed` means Cloudflare reported that the account lacks V1
billable-usage coverage. Monthly rated charges stay unknown. Subscription
commitments and any validated positive rated rows remain separate evidence.
A completed run can also have missing or stale Workers analytics. Keep those data
unknown and record the expected unavailable sources for each deployment. Investigate
a missed heartbeat, loss of a source that previously worked, or pending/failed
notification delivery. See [coverage troubleshooting](troubleshooting.md#unknown-sources-warnings-and-zero-spend-assumptions).

### Healthchecks.io completion signals

For a Healthchecks.io check intended to track scheduled run completion,
put its base UUID ping URL in a protected file such as
`/etc/cloudflare-cost-guard/secrets/healthchecks.url`. The managed installer
requires a regular file owned by root and the service group with mode `0640`.
Set `healthchecks_ping_url_file` to that absolute path in the protected **source**
JSON and use the managed update below. Keep the URL out of command lines, unit
files, source control and logs. If another sender already monitors this guard,
follow the migration steps below before assigning a check.

The supplied service calls `run --scheduled`. With the optional file configured,
the runner writes its normal JSON report to the journal, then POSTs an empty
body to the base ping URL. The signal means a run reached its normal completion
path and every configured account had at least one successful provider read in
that run (`provider_read_succeeded` in the account report). For example, a valid
empty subscription inventory qualifies even if Workers and rated usage are
unavailable. Cached billing evidence cannot qualify. Policy warnings and
pending notifications can accompany a completion ping. Monitor collection
freshness and notification health separately. Configuration, lock, runtime
and guard deadline failures send no success.
Manual CLI runs without `--scheduled`, probes, previews and status reads send no
heartbeat.

The Linux runner allows up to 12 seconds for delivery and one retry for
transient errors. It shortens the delivery deadline for a slow run and skips
delivery if 235 seconds have elapsed since CLI entry. This leaves a five-second
margin against the stock unit's 240-second timeout. systemd measures time from
service startup and can still terminate an unusually slow process. The journal
records `healthchecks heartbeat:` and a sanitized outcome separately from the
guard exit code. Keep a Simple
Schedule with a five-minute period for the stock timer. Compare actual completion
times and gaps in the Healthchecks event log before adjusting grace time.
Verify at least two consecutive timer-triggered completions and matching accepted
pings, then review the 24-hour record for gaps. Do not force a manual run of
an armed service for this check.

**Migrating a separate sender**

1. Identify the existing timer, service, check and alert recipients. Compare its
   conditions for a ping, including any freshness, coverage and delivery checks.
   Keep independent monitoring for any condition the new signal does not cover.
   Preserve the old configuration, secret and service ordering for rollback.
   The installer refuses drop-ins on the managed guard service or timer. A
   drop-in on a separately named sender belongs to that sender.
2. Leave the old sender on its original check. Configure the integrated sender
   with a **different check** during the managed update. Compare its journal
   outcomes with the new check's event log for two consecutive scheduled runs
   and review the 24-hour record. Two senders on one check can mask a failure.
3. Confirm the new check's alert routing before disabling the old sender's
   timer and pausing its old check. If validation fails, keep the old sender
   and check active. To roll back after switching, resume the old check and
   sender, verify its scheduled pings, then remove the optional heartbeat
   setting through a managed update and pause the new check.

If a parallel check is unavailable, you can reuse the existing check in a
handoff. Stage and validate the protected source config first. Immediately after
a fresh accepted legacy ping, record the old timer's enablement, disable and
stop it, and let its service finish. Stop the Guard timer and wait for any active
run to finish. Take the usual backup, apply the managed update below and start
the Guard timer. Keep the existing check routing and verify two scheduled reports
with matching accepted heartbeats. If the integrated signal fails, stop the Guard
timer and wait for its service to finish. Restore the previous config through the
managed installer, restore the old timer's enablement and resume both original
timers. Keep the old unit and its protected configuration for rollback.

## Configuration updates, upgrades and token rotation

For optional Worker cutoff, follow [the arming procedure](automatic-cutoff.md#arm-and-preview).
Initial installation accepts observe only; `install --allow-enforce` is an explicit
exception for an existing managed installation with timer/service inactive. The
ordinary update commands below retain observe mode. Keep automatic restore and
re-enable outside the guard.

The [compatibility delivery](compatibility-delivery.md) corrects zone subscription
collection and cross-endpoint commitment identity, and adds explicit V1 billing
coverage. Review and pin its new delivery commit before upgrading; historical
implementation pins predate these fixes. No new token permissions, purchases or
configuration fields are required. Preserve existing state and latches; there is
no reason to clear SQLite for that compatibility update. The later automatic-cutoff
upgrade adds schema 4 ledger/history tables while preserving earlier data; back up
before upgrading and do not downgrade without a reviewed migration. An old hourly
billing cache stays unverified until the next fetch. Subscription inventory is recollected each run.
After an independently authorized upgrade/probe, inspect
`coverage.billing_account_coverage`, `coverage.billing_info`, `coverage.billing_period`
and each account/configured-zone subscription coverage separately. A
`billing_account_coverage: unavailable` with parsed info is a provider coverage
limitation; do not widen permissions or upgrade a plan to clear it. Absent anchors
must leave the period unverified. Positive rated rows can still alert independently.
No Workers-analytics opt-out was added in this compatibility change.

Stop the timer **before every install/update**; installation does not disable an
already enabled timer and is not a transactional package manager. Wait for the
service to become inactive before replacing managed files; do not proceed while it is active. `stop` on the timer
does not stop a service already running. Check it first; if an administrative
stop is necessary, retain the resulting incomplete-run evidence.

```sh
sudo systemctl stop cloudflare-cost-guard.timer
sudo systemctl status cloudflare-cost-guard.service --no-pager
```

While stopped, back up state/config through your private backup policy. Keep a
root-controlled reviewed source checkout. Edit the protected **source** JSON
(`/root/cfguard-config.json` in the initial guide); for upgrades separately review
and pin the new code before copying it into a root-controlled source location.
Use a new source path rather than blindly overwriting a prior reviewed checkout.
Adding accounts/zones/resources requires exact ID and token-scope review.
Set `CFGUARD_SOURCE` to the root-controlled directory exported from that exact
reviewed delivery commit. For a code upgrade it must be the **new** source
directory, not the original installation snapshot. Replace the placeholder below
before proceeding; keep the timer stopped until every check succeeds.

```sh
CFGUARD_SOURCE=/root/REPLACE_WITH_REVIEWED_PINNED_SOURCE_DIRECTORY
sudo test -f "$CFGUARD_SOURCE/deploy/install.py" || exit 1
sudoedit /root/cfguard-config.json
sudo sh -c 'cd "$1" && exec /usr/bin/python3 -B -m cfguard validate --config /root/cfguard-config.json' cfguard-config "$CFGUARD_SOURCE"
sudo sh -c 'cd "$1" && exec /usr/bin/python3 -B -m cfguard show-policy --config /root/cfguard-config.json' cfguard-config "$CFGUARD_SOURCE"
sudo sh -c 'umask 022; exec /usr/bin/python3 -B "$1/deploy/install.py" install --config /root/cfguard-config.json' cfguard-install "$CFGUARD_SOURCE"
sudo systemd-analyze verify /etc/systemd/system/cloudflare-cost-guard.service /etc/systemd/system/cloudflare-cost-guard.timer
cfguard validate --config /etc/cloudflare-cost-guard/config.json
cfguard probe --config /etc/cloudflare-cost-guard/config.json
```

For warning/hard-limit edits, see [budget alerts](budget-alerts.md). Review
`show-policy` before reinstalling: it uses configuration only, without state, token
reads or provider calls. A threshold newly crossed by existing evidence may notify
on the next run. Warning-only resources require no action/writer/manifest fields.
For armed updates follow the separate `--allow-enforce` procedure; changing
cutoff/source/pricing/quality/period semantics requires a new matching approval.

The wrapper scopes `umask 022` to installer directory creation; it does not relax
explicit secret/config/state modes or repair pre-existing directory permissions.
Installation checks all recorded hashes first.
Editing installed config/code/units by hand causes future install and uninstall
to refuse. Preserve the changed files and marker, review the difference and
restore the exact recorded reviewed content before retrying. Do not delete the
marker, rewrite its hashes, remove foreign files or force-delete directories to
make installation pass. A partially failed install also requires review.
Restart the timer explicitly only after validating the new installed state:

```sh
sudo systemctl start cloudflare-cost-guard.timer
```

Rotate tokens while scheduling is stopped. Securely stage a replacement in the
same protected directory, with root:service-group `0640`, then atomically replace
the configured token file. Never print it. Secret files are external and not
hash-managed, so replacing one at the same path does not require editing config.
Run `probe`, record read-access results, and revoke the old token through the
provider's approved process. Changing the path requires config reinstall. No
executor token belongs in an observe installation.

## Latches and private identity mapping

Trips remain latched through healthy or unknown evidence. Investigate the cause
before explicitly rearming a resource. Replace placeholders locally with the
exact enrolled account/script; do not share real identities in support reports.

```sh
cfguard rearm --config /etc/cloudflare-cost-guard/config.json --account-id ACCOUNT_ID --resource-id SCRIPT_NAME
```

For an existing account billing latch, use `--scope account --account-id ACCOUNT_ID
--product billing` with the same command/config. Rearm changes local state only;
it never re-enables endpoints or recreates scripts. For budget cutoff, known
terminal `worker_deleted`, `endpoints_disabled` and `not_applied` attempts are
archived; all usage and audit data remain. Pending/uncertain attempts block rearm.
A same-period budget still above threshold can trigger another armed attempt after
rearm. Legacy partial/verified-public-cutoff evidence retains its restriction.
Preserve evidence and follow [cutoff recovery](automatic-cutoff.md#result-and-recovery).

Reports use stable hashed `resource_ref` values. `status --show-identities`
explicitly adds a private mapping to provider IDs. Use it only locally with the
same installed command/config and never attach its output to Git/issues/chat.
A successful `status` exit means local state was read, not that collection is healthy.

## State backup and restore

Stop the timer, wait for any service to finish and confirm no direct CLI run is
active. Use the SQLite backup API under the process lock as the service user.
The destination must be new; choose another private name if it already exists.
The following wrapper enters the installed directory as the service user:

```sh
sudo -u cloudflare-cost-guard sh -c 'cd /opt/cloudflare-cost-guard && exec /usr/bin/python3 -B -' <<'PY'
from pathlib import Path
from cfguard.state import RunLock, Store
state = Path('/var/lib/cloudflare-cost-guard')
with RunLock(state), Store(state) as store:
    store.backup(state / 'operator-backup.sqlite3')
PY
```

Copy that snapshot through your existing private external backup process; retain
its protected permissions and integrity evidence. It contains identities, latches
and private operational history. A local snapshot alone is not disaster recovery.
Monitor disk usage: the application has no disk quota, automatic incident purge
or backup retention policy. Do not copy an active SQLite file casually or delete
state to clear an unknown result.

Restore first into a **new empty**, service-owned mode `0700` directory. For
example, after confirming `/var/lib/cloudflare-cost-guard-restore` is absent:

```sh
sudo install -d -o cloudflare-cost-guard -g cloudflare-cost-guard -m 0700 /var/lib/cloudflare-cost-guard-restore
sudo -u cloudflare-cost-guard sh -c 'cd /opt/cloudflare-cost-guard && exec /usr/bin/python3 -B -' <<'PY'
from pathlib import Path
from cfguard.state import Store
Store.restore(Path('/var/lib/cloudflare-cost-guard/operator-backup.sqlite3'),
              Path('/var/lib/cloudflare-cost-guard-restore'))
PY
```

`Store.restore` validates SQLite integrity/current schema and refuses an occupied
target. It does not switch the running installation. With timer/service stopped,
an administrator must preserve the old state directory intact and activate the
restored directory at the configured `/var/lib/cloudflare-cost-guard` path using
a separately reviewed filesystem plan. The installed unit permits writes only
at its fixed state path. Check ownership and inspect local `status` before an
explicit restart; retain both original state and backup. Restore never reopens
provider endpoints. No database schema downgrade is implemented.

## Rollback and uninstall

Disable only this application's timer, stop its service and preserve configuration,
credentials and state. From a trusted root-controlled checkout:

```sh
sudo systemctl disable --now cloudflare-cost-guard.timer
sudo systemctl stop cloudflare-cost-guard.service
sudo sh -c 'umask 022; exec /usr/bin/python3 -B /root/cfguard-source/deploy/install.py uninstall'
```

Uninstall verifies ownership/hashes, removes only recorded package/config/unit
files, and retains state, secret files, service identity, marker and unrelated
backups. It makes no provider calls and never reopens endpoints. Operator changes
cause a refusal; review them instead of bypassing ownership protection. A retained
installation can be reinstalled through its marker. Revoke obsolete credentials
through the approved provider process when retiring it.

Code rollback means reinstalling a previous reviewed, root-controlled checkout
with a compatible state schema, while scheduling remains stopped. There is no
automatic remote rollback or downgrade migration. Do not turn monitoring back on
until local validation and approved read-only checks have been reviewed.
