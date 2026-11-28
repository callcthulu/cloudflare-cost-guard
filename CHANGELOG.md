# Changelog

Changes are recorded here before a release is tagged. No stable release or
production-readiness certification is claimed.

## [Unreleased]

## [0.1.0-alpha.1] - 2026-11-28

### Sharing preparation

- Credential-free synthetic monitoring demo with temporary state and simulated
  delivery; shows incident deduplication, unknown evidence and affirmative recovery.
- Monitoring-led README/About positioning and prepared alpha prerelease notes.
  No live deployment or external announcement follows from this preparation.

### Fixed

- Malformed HTTP responses now produce sanitized, bounded transport failures:
  Cloudflare reads retain retry limits, mutations remain one attempt with read-only
  reconciliation, public probes stay unknown, and legacy webhook failures back off.
- Setup/troubleshooting now matches native notification channels, the isolated test
  command, per-destination delivery limits, schema 6 and stopped observe disarming.
  See the [solution audit](docs/solution-audit-2026-10-28.md).

### Added

- Optional scheduled [Healthchecks.io completion signal](docs/runbook.md#healthchecksio-completion-signals).
  A ping requires a current successful provider read for every configured account.
  The runbook covers migration from a separate sender and rollback.
- Optional integrated `cfguard.monitoring` sampler/watcher for guard liveness,
  delayed notifications, every validated positive USD subscription row, and
  explicit Worker/zone inventory baselines. Sanitized observations can cross a
  narrow SSH read boundary to an independent host. Default watch is stateless
  preview; explicit local persistence adds bounded reminders, coverage-loss
  history, recovery and destination-bound verified-TLS SMTP delivery. Separate
  systemd templates are supplied but the main installer does not activate them.
  See [monitoring setup](docs/monitoring.md) and its
  [verification boundaries](docs/monitoring-verification.md).

- Native email (TLS SMTP), Telegram, Slack and Discord destinations alongside the
  backward-compatible generic JSON receiver; configurable combinations, incident
  recipient snapshots and independent retry/cancellation state per destination.
- Configuration-only `test-notification` preview and explicit `--send` for one
  selected synthetic message without Cloudflare calls or backlog delivery. See
  [notification setup](docs/notifications.md). Live receipt remains an operator gate.

- Optional multiple USD/percentage resource-budget warnings, warning-only budgets
  without a hard limit, and configuration-only `show-policy` inspection. Warning
  edits preserve cutoff approval; equivalent effective warning thresholds share
  period deduplication. Current policies appear alongside execution state in `status`.
- Priority delivery for due notifications: cutoff outcomes before warnings before
  routine events, within the shared per-run delivery limit. See
  [budget alerts](docs/budget-alerts.md) and [verification](docs/budget-alerts-evidence.md).
  Historical cutoff evidence is unchanged.

- Optional automatic USD-budget cutoff for explicitly enrolled stateless HTTP
  Workers: destructive non-forced script deletion or workers.dev/preview-only
  disablement. Initial installation stays observe-only; existing installations
  require explicit arming, a separate writer and pinned version 2 owner approval.
- Persistent, deduplicated per-minute request accounting with a configured CPU
  planning reserve, or a partial largest-rated-line account floor. Quality acceptance
  is explicit; below-threshold partial evidence remains unknown. No maximum invoice
  or measured CPU guarantee is made.
- `prepare-cutoff` creates an unarmed external approval template; preview sends
  no provider write and adds no ledger, outbox or intent. Schema 4 preserves earlier state and adds usage/intent history. Manual
  rearm archives known terminal budget attempts without erasing usage; uncertain
  attempts are reconciled read-only without automatic write retry or restoration.

See [automatic cutoff](docs/automatic-cutoff.md) for configuration, scope and
verification limits. This feature is tested offline, not proved by a live canary.

### Fixed

- Make the JSON parser error regression independent of platform nesting limits;
  production parsing and error guards are unchanged.
- Use the singular zone subscription object endpoint while preserving strict
  completeness checks on account lists.
- Reconcile duplicate account/zone subscription appearances by owning account and
  verified provider ID; conflicts leave the commitment total unknown.
- Parse V1 billing-info coverage explicitly. Uncovered/empty accounts do not become
  zero balances; missing anchors cannot verify a period. Hourly cache restoration
  preserves coverage without elevating stale, previous-period or old-format proof.

See the [compatibility delivery](docs/compatibility-delivery.md) for regression
evidence, independent review and upgrade boundaries.

### Earlier additions

- Python 3.11+ standard-library CLI for configuration validation, capability probes,
  bounded observe runs, status, explicit rearm and enforcement preview.
- Multiple-account and configured-zone subscription inventory, approximate Workers
  request analytics and incremental V1 Alpha rated rows where provider access exists.
  Unknown totals, unsupported CPU totals and coverage limits remain explicit.
- Separate usage/charge/commitment evidence, Decimal policy calculations, SQLite
  incidents/latches/action intents and a persistent notification outbox.
- A legacy raw-threshold Worker endpoint executor tested with fake providers; its
  exact-evidence/inventory path remains blocked by current real-source limitations.
- Linux systemd installer and synthetic disposable-host lifecycle checks. Installation
  does not start or enable the timer.
- Offline synthetic regression tests, sanitized review records and documentation of
  architecture, configuration, operations, threat boundaries and pending live gates.
- Contribution, support, conduct and security-reporting guidance; bug/feature and
  pull request templates; and publication/maintenance procedures.

### Verification limits

Recorded offline and disposable Linux evidence is described in
[docs/evidence.md](docs/evidence.md). See [the alpha release notes](docs/releases/v0.1.0-alpha.1.md)
for the published source, verification scope and live acceptance checks.
