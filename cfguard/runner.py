"""One-shot orchestration with bounded execution and sanitized output."""
import argparse
import hashlib
import json
import os
import signal
import sqlite3
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .config import ConfigError, load_config
from .config import billing_window
from .models import Decision, RatedCharge, ResourceKey, Snapshot
from .notify import deliver, ping_healthchecks
from .policy import evaluate
from .state import Locked, RunLock, Store, encode, resource_label


class RunDeadline(Exception):
    pass


@contextmanager
def time_budget(seconds):
    if hasattr(signal, 'setitimer'):
        previous = signal.getsignal(signal.SIGALRM)
        def expired(*_):
            raise RunDeadline('run deadline exceeded')
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    else:
        yield  # Offline Windows testing; production requires systemd/Linux deadline.


def account_label(account_id):
    return hashlib.sha256(account_id.encode()).hexdigest()[:16]


def report_coverage(coverage):
    return {(key.split(':', 1)[0] + ':' + account_label(key.split(':', 1)[1])
             if key.startswith('subscriptions.zone:') else key): value
            for key, value in coverage.items()}


def policy_report(config):
    """Inspect configured values without credentials, state or provider access."""
    from .budget import warning_threshold_usd
    policies = []
    for resource in config.resources:
        budget = resource.budget
        if budget is None:
            continue
        policies.append({'resource_ref': resource_label(resource.key), 'currency': 'USD',
                         'source': budget.source, 'action': resource.permitted_action,
                         'hard_limit_usd': str(budget.hard_limit_usd) if budget.hard_limit_usd is not None else None,
                         'cutoff_enabled': bool(config.mode == 'enforce' and budget.hard_limit_usd is not None
                                                and resource.permitted_action and resource.executor_token_file
                                                and resource.approved_manifest_file and resource.approved_manifest_digest),
                         'warnings': [{'usd': str(w.usd) if w.usd is not None else None,
                                       'percent': str(w.percent) if w.percent is not None else None,
                                       'threshold_usd': str(warning_threshold_usd(budget, w))}
                                      for w in budget.warnings]})
    notification = config.notification
    target_specs = (notification['targets'] if notification and 'targets' in notification else
                    ({'id': 'legacy-webhook', 'type': 'webhook'},) if notification else ())
    return {'mode': config.mode, 'approval_checked': False, 'policies': policies,
            'notification': {'configured': bool(notification),
                             'max_attempts': notification.get('max_attempts', 3) if notification else 0,
                             'targets': [{'target_ref': hashlib.sha256(target['id'].encode()).hexdigest()[:16],
                                          'type': target['type']} for target in target_specs]}}


def cutoff_notification(resource, result, decision=None):
    """A confirmed action and an attempted/uncertain action are distinct events."""
    payload = {'reason_code': 'cutoff_result', 'status': result.status,
               'resource_ref': resource_label(resource.key), 'action': resource.permitted_action,
               'scope': result.verification.get('scope'), 'action_reason': result.verification.get('reason')}
    if resource.budget is not None:
        if decision is not None:
            from .budget import budget_context
            payload.update(budget_context(resource, decision))
        else:
            payload.update({'value': None, 'hard_limit_usd': str(resource.budget.hard_limit_usd)
                            if resource.budget.hard_limit_usd is not None else None,
                            'currency': 'USD', 'period_start': None, 'period_end': None,
                            'source': resource.budget.source, 'quality': 'unknown'})
    return payload


def _rated_snapshot(store, account, snapshot, now, fetch):
    cache_key = 'rated_cache:' + account.account_id
    if fetch:
        store.set_meta('rated_fetch:' + account.account_id, now.isoformat())
        metadata = {key: value for key, value in snapshot.coverage.items()
                    if key.startswith('rated_') or key.startswith('billing_')}
        store.set_meta(cache_key, encode({'rows': snapshot.rated_charges,
            'coverage': snapshot.coverage.get('rated_usage', 'unknown'),
            'metadata': metadata, 'billing_day': account.billing_day, 'fetched_at': now.isoformat()}))
        return snapshot
    cached = store.get_meta(cache_key)
    if not cached:
        return snapshot
    raw = json.loads(cached)
    rows = []
    for row in raw['rows']:
        row = dict(row)
        row['key'] = ResourceKey(**row['key'])
        row['amount'] = Decimal(row['amount']) if row['amount'] is not None else None
        for name in ('period_start', 'period_end'):
            row[name] = datetime.fromisoformat(row[name])
        rows.append(RatedCharge(**row))
    fetched_at = datetime.fromisoformat(raw['fetched_at'])
    age = (now - fetched_at).total_seconds()
    coverage = dict(snapshot.coverage)
    fresh = 0 <= age <= 3900
    metadata = raw.get('metadata', {})  # Old cache entries carry no coverage proof.
    if fresh and metadata:
        coverage.update(metadata)
    else:
        problem = 'stale_cache' if not fresh else 'cache_metadata_missing'
        coverage['billing_info'] = 'unknown:' + problem
        coverage['billing_account_coverage'] = 'unknown:' + problem
    coverage['rated_usage'] = raw['coverage'] if fresh else 'stale'
    try:
        valid_until = datetime.fromisoformat(metadata.get('billing_period_valid_until', '').replace('Z', '+00:00'))
        period_valid = (valid_until.tzinfo is not None and valid_until.utcoffset().total_seconds() == 0
                        and fetched_at <= now < valid_until <= billing_window(now, account.billing_day)[1])
    except (ValueError, TypeError, AttributeError):
        period_valid = False
    if (not fresh or not period_valid or not account.billing_period_verified
            or metadata.get('billing_info') != 'parsed' or metadata.get('billing_account_coverage') != 'covered'
            or raw.get('billing_day') != account.billing_day
            or billing_window(fetched_at, account.billing_day) != billing_window(now, account.billing_day)):
        coverage['billing_period'] = 'unverified'
        coverage.pop('billing_period_valid_until', None)
    return replace(snapshot, rated_charges=tuple(rows), coverage=coverage)


def run_once(config, *, now=None, client_factory=None, probe=False, preview=False):
    from .cloudflare import Client, CloudflareError
    now = now or datetime.now(timezone.utc)
    factory = client_factory or Client
    started = time.monotonic()
    report = {'mode': 'probe' if probe else 'enforce-preview' if preview else config.mode,
              'accounts': [], 'scheduler': 'on_time', 'collection': 'unknown',
              'notification': {'delivered': 0, 'failed': 0, 'pending': 0}, 'actions': [], 'budget_warnings': []}
    conditions = set()
    with RunLock(config.state_dir), Store(config.state_dir) as store:
        with time_budget(config.run_timeout_seconds):
            if not probe and not preview:
                from .notify import prepare_notifications
                prepare_notifications(store, config.notification, now)
            last_attempt = store.get_meta('last_attempt')
            if last_attempt:
                gap = (now - datetime.fromisoformat(last_attempt)).total_seconds()
                if gap < 0 or gap > config.heartbeat_max_age_seconds:
                    report['scheduler'] = 'missed_runs'
                    conditions.add(3)
                    if not probe and not preview:
                        store.enqueue('scheduler:' + last_attempt, {'reason_code': 'missed_runs'}, now)
            if not probe and not preview:
                store.set_meta('last_attempt', now.isoformat())
            for account in config.accounts:
                label = account_label(account.account_id)
                last_fetch = store.get_meta('rated_fetch:' + account.account_id)
                age = (now - datetime.fromisoformat(last_fetch)).total_seconds() if last_fetch else None
                rated_guard = any(r.key.account_id == account.account_id and r.budget is not None
                                  and r.budget.source == 'account_rated_observed' for r in config.resources)
                fetch_rated = probe or rated_guard or age is None or age < 0 or age >= 3600
                client = None
                try:
                    client = factory(account.read_token_file)
                    snapshot = client.collect(account, now, include_rated=fetch_rated)
                    # Only this collection can prove liveness, before adding hourly cached evidence.
                    provider_read_succeeded = (
                        any(status == 'complete' for source, status in snapshot.coverage.items()
                            if source.startswith('subscriptions.'))
                        or snapshot.coverage.get('billing_info') == 'parsed'
                        or bool(snapshot.rated_charges)
                        or any(row.value is not None for row in snapshot.observations)
                    )
                    if not probe and not preview:
                        snapshot = _rated_snapshot(store, account, snapshot, now, fetch_rated)
                        store.save_snapshot(snapshot)
                    decisions = evaluate(config, snapshot, store.prior())
                    from .budget import evaluate_budget
                    decisions += tuple(evaluate_budget(config, resource, snapshot, store, now,
                                                       persist=not probe and not preview)
                                       for resource in config.resources
                                       if resource.key.account_id == account.account_id and resource.budget is not None)
                    decisions += (Decision(ResourceKey(account.account_id, 'account', 'monitor'),
                                           'healthy', 'collection_complete', metric='collection'),)
                except RunDeadline:
                    raise
                except (CloudflareError, OSError, ValueError, TypeError, KeyError):
                    provider_read_succeeded = False
                    snapshot = Snapshot(account.account_id, (), (), (), {'collection': 'unknown'}, now)
                    decisions = (Decision(ResourceKey(account.account_id, 'account', 'monitor'),
                                          'unknown', 'collection_failed', metric='collection'),)
                if not probe and not preview:
                    store.record_decisions(decisions, now)
                from .budget import budget_warning_events
                for resource in config.resources:
                    if resource.key.account_id != account.account_id or resource.budget is None:
                        continue
                    guard = next((d for d in decisions if d.key == resource.key and d.metric == 'guard_cost_usd'), None)
                    if guard is not None:
                        events = budget_warning_events(resource, guard)
                        if events:
                            conditions.add(4)
                            report['budget_warnings'].extend(payload for _, payload in events)
                        if not probe and not preview:
                            for identity, payload in events:
                                store.enqueue(identity, payload, now, priority=10)
                statuses = [d.status for d in decisions]
                if 'unknown' in statuses:
                    conditions.add(3)
                if 'tripped' in statuses or 'warning' in statuses:
                    conditions.add(4)
                report['accounts'].append({'account_ref': label, 'coverage': report_coverage(snapshot.coverage),
                    'provider_read_succeeded': provider_read_succeeded,
                    'decisions': [{'scope': d.key.scope, 'resource_ref': resource_label(d.key), 'status': d.status,
                                   'reason_code': d.reason_code, 'metric': d.metric,
                                   'value': str(d.value) if d.value is not None else None,
                                   'unit': d.unit, 'currency': d.currency} for d in decisions]})
                if not probe and client is not None and (config.mode == 'enforce' or preview):
                    from .cutoff import run_budget_cutoff
                    for resource in config.resources:
                        if resource.key.account_id != account.account_id or resource.budget is None:
                            continue
                        if resource.budget.hard_limit_usd is None:
                            continue
                        proposed = any(d.key == resource.key and d.metric == 'guard_cost_usd'
                                       and d.proposed_action for d in decisions)
                        if not proposed and store.intent(resource.key) is None:
                            continue
                        result = run_budget_cutoff(config, resource, snapshot, client, factory, store, now,
                                                   preview=preview,
                                                   clock=lambda: now + timedelta(seconds=time.monotonic() - started))
                        report['actions'].append({'status': result.status, 'attempt_id': result.attempt_id,
                                                  'resource_ref': resource_label(resource.key),
                                                  'scope': result.verification.get('scope'),
                                                  'reason_code': result.verification.get('reason')})
                        if not preview:
                            guard = next((d for d in decisions if d.key == resource.key and d.metric == 'guard_cost_usd'), None)
                            store.enqueue('cutoff:' + (result.attempt_id or resource_label(resource.key)) + ':' + result.status,
                                          cutoff_notification(resource, result, guard), now, priority=100)
                        if result.status not in {'worker_deleted', 'endpoints_disabled'} and not preview:
                            conditions.add(5)
                    from .actions import preflight, execute, reconcile
                    reconciled = set()
                    if not preview:
                        for resource in config.resources:
                            if resource.key.account_id != account.account_id or resource.budget is not None:
                                continue
                            intent = store.intent(resource.key)
                            if intent and intent['status'] in ('pending', 'partial', 'failed'):
                                result = reconcile(resource, config, client, store)
                                reconciled.add(resource.key)
                                report['actions'].append({'status': result.status, 'attempt_id': result.attempt_id,
                                                          'resource_ref': resource_label(resource.key)})
                                store.enqueue('cutoff:' + result.attempt_id + ':' + result.status,
                                              {'reason_code': 'cutoff_result', 'status': result.status,
                                               'resource_ref': resource_label(resource.key)}, now, priority=100)
                                if result.status != 'verified_public_cutoff':
                                    conditions.add(5)
                    for decision in decisions:
                        if not decision.proposed_action or decision.key in reconciled:
                            continue
                        if any(r.key == decision.key and r.budget is not None for r in config.resources):
                            continue
                        intent = store.intent(decision.key)
                        if intent and intent['status'] == 'verified_public_cutoff':
                            continue
                        resource = next(r for r in config.resources if r.key == decision.key)
                        try:
                            # Observe and preview never load the executor credential.
                            action_client = client if preview else factory(resource.executor_token_file)
                            plan = preflight(decision, config, action_client)
                            if preview:
                                report['actions'].append({'status': 'proposed', 'baseline_digest': plan.baseline_digest})
                            else:
                                result = execute(plan, action_client, store)
                                report['actions'].append({'status': result.status, 'attempt_id': result.attempt_id})
                                store.enqueue('cutoff:' + result.attempt_id + ':' + result.status,
                                              {'reason_code': 'cutoff_result', 'status': result.status}, now, priority=100)
                                if result.status != 'verified_public_cutoff':
                                    conditions.add(5)
                        except RunDeadline:
                            raise
                        except (CloudflareError, OSError, ValueError, TypeError, KeyError):
                            report['actions'].append({'status': 'failed', 'reason_code': 'preflight_or_execution_blocked'})
                            conditions.add(5)
                            if not preview:
                                store.enqueue('blocked:' + hashlib.sha256(encode(decision.key).encode()).hexdigest(),
                                              {'reason_code': 'cutoff_blocked'}, now, priority=100)
            if not probe and not preview:
                report['notification'] = deliver(store, config.notification, now)
                if (report['notification']['failed'] or report['notification']['pending']
                        or report['notification'].get('cancelled', 0)):
                    conditions.add(5)
                store.set_meta('last_finished', now.isoformat())
                store.set_meta('last_collection_healthy', str(3 not in conditions).lower())
                if 3 not in conditions:
                    store.set_meta('last_collection_success', now.isoformat())
            report['collection'] = 'unknown' if 3 in conditions else 'complete'
    report['elapsed_seconds'] = round(time.monotonic() - started, 3)
    # Failure > threshold incident > collection unknown > healthy; config errors precede I/O.
    return max(conditions, default=0), report


def _prepare_cutoff(config, args):
    """Write an unarmed template outside the source tree; never invent approval."""
    from .budget import policy_digest
    if not args.account_id or not args.resource_id or args.scope != 'resource' or args.output is None:
        raise ConfigError('prepare-cutoff needs an exact resource and new external output file')
    key = ResourceKey(args.account_id, 'resource', args.product, args.resource_id)
    resource = next((r for r in config.resources if r.key == key), None)
    if (resource is None or resource.budget is None or resource.budget.hard_limit_usd is None
            or resource.permitted_action is None):
        raise ConfigError('budget cutoff resource is not enrolled')
    output = args.output.absolute()
    if output.is_symlink() or output.resolve().is_relative_to(Path(__file__).resolve().parent.parent):
        raise ConfigError('approval templates belong outside the source tree')
    template = {'version': 2, 'approval_reference': 'PENDING_OWNER_APPROVAL',
                'expires_at': 'REPLACE_WITH_FUTURE_UTC_TIMESTAMP',
                'resource': {'account_id': key.account_id, 'product': key.product, 'resource_id': key.resource_id},
                'action': resource.permitted_action,
                'budget_digest': policy_digest(resource, next(a for a in config.accounts if a.account_id == key.account_id)),
                'accept_approximate': resource.budget.accept_approximate,
                'accept_partial': resource.budget.accept_partial,
                'acknowledge_deletion': False, 'restore_source_confirmed': False,
                'stateless_worker_confirmed': False}
    fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(json.dumps(template, indent=2) + '\n')
    return {'template_created': True, 'armed': False, 'resource_ref': resource_label(key), 'provider_writes': 0}


def main(argv=None):
    # The managed service has a 240s timeout. Leave time for startup and shutdown.
    heartbeat_deadline = time.monotonic() + 240 - 5
    parser = argparse.ArgumentParser(description='Cloudflare budget guard with explicitly armed Worker cutoffs; not a guaranteed bill cap.')
    parser.add_argument('command', choices=('validate', 'show-policy', 'probe', 'run', 'status', 'rearm', 'enforce-preview', 'prepare-cutoff', 'test-notification'))
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--account-id')
    parser.add_argument('--product', default='workers')
    parser.add_argument('--resource-id')
    parser.add_argument('--scope', choices=('account', 'resource'), default='resource')
    parser.add_argument('--output', type=Path, help='prepare-cutoff only: new approval template outside source')
    parser.add_argument('--show-identities', action='store_true',
                        help='status only: include private local resource mapping; do not share output')
    parser.add_argument('--target', help='test-notification only: exact configured target ID')
    parser.add_argument('--send', action='store_true', help='test-notification only: send one synthetic notification')
    parser.add_argument('--scheduled', action='store_true',
                        help='run only: enable the configured Healthchecks completion signal')
    args = parser.parse_args(argv)
    heartbeat_file = None
    try:
        config = load_config(args.config)
        if args.show_identities and args.command != 'status':
            raise ConfigError('private mapping is a status-only option')
        if args.output is not None and args.command != 'prepare-cutoff':
            raise ConfigError('output is a prepare-cutoff-only option')
        if (args.target is not None or args.send) and args.command != 'test-notification':
            raise ConfigError('notification test flags require test-notification')
        if args.scheduled and args.command != 'run':
            raise ConfigError('scheduled flag requires run')
        if args.command == 'validate':
            report, code = {'valid': True, 'mode': config.mode, 'accounts': len(config.accounts),
                            'resources': len(config.resources)}, 0
        elif args.command == 'show-policy':
            report, code = policy_report(config), 0
        elif args.command == 'test-notification':
            if args.target is None:
                raise ConfigError('notification test requires an exact target')
            from .notify import test_notification
            try:
                with time_budget(min(config.run_timeout_seconds, 60)):
                    report = test_notification(config.notification, args.target, send=args.send)
            except ValueError:
                raise ConfigError('notification target is not configured') from None
            code = 0 if report.get('preview') or report.get('accepted') else 5
        elif args.command in ('run', 'probe', 'enforce-preview'):
            code, report = run_once(config, probe=args.command == 'probe', preview=args.command == 'enforce-preview')
            if args.scheduled:
                heartbeat_file = config.healthchecks_ping_url_file
        elif args.command == 'prepare-cutoff':
            report, code = _prepare_cutoff(config, args), 0
        else:
            with RunLock(config.state_dir), Store(config.state_dir) as store:
                if args.command == 'rearm':
                    if not args.account_id or args.scope == 'resource' and not args.resource_id:
                        raise ConfigError('rearm requires exact enrolled resource')
                    key = ResourceKey(args.account_id, args.scope, args.product,
                                      args.resource_id if args.scope == 'resource' else None)
                    enrolled = ({r.key for r in config.resources} if args.scope == 'resource' else
                                {k for k in store.prior() if k.scope == 'account' and
                                 k.account_id in {a.account_id for a in config.accounts}})
                    if key not in enrolled:
                        raise ConfigError('resource not enrolled')
                    store.rearm(key)
                    report = {'rearmed': True, 'remote_changes': 0}
                else:
                    states = tuple(store.prior().values())
                    report = {'last_attempt': store.get_meta('last_attempt'),
                              'last_finished': store.get_meta('last_finished'),
                              'last_collection_success': store.get_meta('last_collection_success'),
                              'last_collection_healthy': store.get_meta('last_collection_healthy'),
                              'pending_notifications': store.pending_count(),
                              'notification_delivery': store.delivery_summary(),
                              'tripped': sum(s.status == 'tripped' for s in states),
                              'policies': policy_report(config)['policies'],
                              'resources': [{'resource_ref': resource_label(key), 'status': state.status,
                                             'execution_status': state.execution_status}
                                            for key, state in store.prior().items()]}
                    if args.show_identities:
                        keys = set(store.prior()) | {r.key for r in config.resources}
                        report['private_identity_mapping'] = [
                            {'resource_ref': resource_label(key), 'identity': json.loads(encode(key))}
                            for key in sorted(keys, key=lambda key: resource_label(key))]
                code = 0
    except ConfigError:
        report, code = {'error': 'invalid_configuration'}, 2
    except Locked:
        report, code = {'error': 'overlapping_run'}, 3
    except RunDeadline:
        report, code = {'error': 'run_deadline_exceeded', 'collection': 'unknown'}, 3
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        report, code = {'error': 'runtime_failure'}, 3
    print(json.dumps(report, sort_keys=True, allow_nan=False,
                     indent=2 if args.command == 'show-policy' else None), flush=True)
    if heartbeat_file is not None:
        remaining = heartbeat_deadline - time.monotonic()
        if not all(account['provider_read_succeeded'] for account in report['accounts']):
            outcome = 'skipped_collection_failed'
        elif remaining <= 0:
            outcome = 'skipped_service_deadline'
        else:
            try:
                with time_budget(min(12, remaining)):
                    outcome = ping_healthchecks(heartbeat_file)
            except RunDeadline:
                outcome = 'transport_deadline'
        print(f'healthchecks heartbeat: {outcome}', file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
