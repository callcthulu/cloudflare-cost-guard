import contextlib
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from cfguard.cloudflare import Client, HttpResponse
from cfguard.models import AccountConfig, Config
from cfguard.notify import ping_healthchecks
from cfguard.runner import RunDeadline, main


URL = 'https://hc-ping.com/00000000-0000-4000-8000-000000000000'
URL_FILE = Path('/private/healthchecks.url')


class HealthchecksTests(unittest.TestCase):
    def scheduled_collection(self, root, account_ids, responses):
        token = root / 'token'
        token.write_text('synthetic-token')
        token.chmod(0o600)
        url_file = root / 'check'
        url_file.write_text(URL)
        url_file.chmod(0o600)
        accounts = tuple(AccountConfig(key, key, token, 1, Decimal('0'), 'USD') for key in account_ids)
        config = Config(accounts=accounts, state_dir=root / 'state', healthchecks_ping_url_file=url_file)

        def transport(request, timeout):
            for suffix, result in responses.items():
                if request.full_url.endswith(suffix):
                    return HttpResponse(200, json.dumps({'success': True, 'result': result}).encode(), {})
            return HttpResponse(403, b'', {})

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch('cfguard.runner.load_config', return_value=config), \
                patch.object(Client, '_transport', side_effect=transport), \
                patch('cfguard.notify._post', return_value=200) as post, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            main(['run', '--scheduled', '--config', '/unused'])
        return json.loads(stdout.getvalue()), stderr.getvalue(), post.call_count

    def test_any_account_without_a_live_read_suppresses_ping(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.subTest('all reads denied'):
                _, outcome, posts = self.scheduled_collection(root, ('first',), {})
                self.assertEqual((posts, outcome), (0, 'healthchecks heartbeat: skipped_collection_failed\n'))
            with self.subTest('only subscriptions available'):
                responses = {'/accounts/first/subscriptions': []}
                report, outcome, posts = self.scheduled_collection(root, ('first',), responses)
                self.assertEqual(report['collection'], 'unknown')
                self.assertEqual((posts, outcome), (1, 'healthchecks heartbeat: accepted\n'))
            with self.subTest('second account unavailable'):
                _, outcome, posts = self.scheduled_collection(root, ('first', 'second'), responses)
                self.assertEqual((posts, outcome), (0, 'healthchecks heartbeat: skipped_collection_failed\n'))

    def test_cached_billing_metadata_cannot_authorize_heartbeat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            responses = {'/billable-usage/info': {'covered': False, 'subscriptions': []}}
            _, _, posts = self.scheduled_collection(root, ('first',), responses)
            self.assertEqual(posts, 1)
            report, outcome, posts = self.scheduled_collection(root, ('first',), {})
            self.assertEqual(report['accounts'][0]['coverage']['billing_info'], 'parsed')
            self.assertEqual((posts, outcome), (0, 'healthchecks heartbeat: skipped_collection_failed\n'))

    def test_ping_retries_transient_failure_without_sending_run_data(self):
        for first_error in (OSError(URL), HTTPError(URL, 503, URL, None, None)):
            with self.subTest(error=type(first_error)), \
                    patch('cfguard.notify._protected_text', return_value=URL), \
                    patch('cfguard.notify.time.sleep'), \
                    patch('cfguard.notify._post', side_effect=[first_error, 200]) as post:
                self.assertEqual(ping_healthchecks(URL_FILE), 'accepted')
                self.assertEqual([call.args for call in post.call_args_list], [(URL, b'')] * 2)

    def test_ping_rejects_unsafe_and_non_success_destinations(self):
        with patch('cfguard.notify._post') as post:
            for invalid in (URL + '/start', URL + '?create=1', URL.replace('hc-ping.com', 'example.com')):
                with self.subTest(invalid=invalid), patch('cfguard.notify._protected_text', return_value=invalid):
                    self.assertEqual(ping_healthchecks(URL_FILE), 'invalid_destination')
            with patch('cfguard.notify._protected_text', side_effect=OSError(URL)):
                self.assertEqual(ping_healthchecks(URL_FILE), 'invalid_destination')
            post.assert_not_called()
        with patch('cfguard.notify._protected_text', return_value=URL), \
                patch('cfguard.notify._post', side_effect=HTTPError(URL, 404, URL, None, None)) as post:
            self.assertEqual(ping_healthchecks(URL_FILE), 'http_404')
            post.assert_called_once()

    def test_malformed_transport_response_preserves_report_and_exit_code(self):
        config = Config(healthchecks_ping_url_file=URL_FILE)
        report = {'accounts': [{'provider_read_succeeded': True}]}
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch('cfguard.runner.load_config', return_value=config), \
                patch('cfguard.runner.run_once', return_value=(4, report)), \
                patch('cfguard.notify._protected_text', return_value=URL), \
                patch('urllib.request.OpenerDirector.open', side_effect=ValueError('private response')) as send, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(['run', '--scheduled', '--config', '/unused']), 4)
        self.assertEqual(json.loads(stdout.getvalue()), report)
        self.assertEqual(stderr.getvalue(), 'healthchecks heartbeat: transport_error\n')
        send.assert_called_once()

    def invoke(self, command, provider_read=True, code=5, *, deadline=False, configured=True):
        report = {'collection': 'unknown', 'accounts': [{'provider_read_succeeded': provider_read}]}
        config = Config(healthchecks_ping_url_file=URL_FILE if configured else None)
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch('cfguard.runner.load_config', return_value=config), \
                patch('cfguard.runner.run_once', return_value=(code, report),
                      side_effect=RunDeadline if deadline else None) as run, \
                patch('cfguard.runner.ping_healthchecks', return_value='transport_error') as ping, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            def after_report(url_file):
                self.assertEqual(url_file, URL_FILE)
                self.assertEqual(json.loads(stdout.getvalue()), report)
                return 'transport_error'

            ping.side_effect = after_report
            result = main([*command, '--config', '/unused'])
        return result, ping.call_count, run.call_count, stderr.getvalue()

    def test_completed_run_reports_even_with_incident_and_keeps_exit_status(self):
        for code in (0, 3, 4, 5):
            with self.subTest(code=code):
                self.assertEqual(self.invoke(['run', '--scheduled'], code=code),
                                 (code, 1, 1, 'healthchecks heartbeat: transport_error\n'))

    def test_slow_run_preserves_exit_and_bounds_heartbeat_by_managed_service_time(self):
        with patch('cfguard.runner.time.monotonic', side_effect=[1000, 1230]), \
                patch('cfguard.runner.time_budget') as budget:
            self.assertEqual(self.invoke(['run', '--scheduled']),
                             (5, 1, 1, 'healthchecks heartbeat: transport_error\n'))
            self.assertGreater(budget.call_args.args[0], 0)
            self.assertLess(budget.call_args.args[0], 10)
        with patch('cfguard.runner.time.monotonic', side_effect=[1000, 1239]):
            self.assertEqual(self.invoke(['run', '--scheduled']),
                             (5, 0, 1, 'healthchecks heartbeat: skipped_service_deadline\n'))

    def test_incomplete_runs_and_other_entry_points_do_not_ping(self):
        self.assertEqual(self.invoke(['run', '--scheduled'], provider_read=False),
                         (5, 0, 1, 'healthchecks heartbeat: skipped_collection_failed\n'))
        self.assertEqual(self.invoke(['run', '--scheduled'], deadline=True), (3, 0, 1, ''))
        self.assertEqual(self.invoke(['run', '--scheduled'], configured=False), (5, 0, 1, ''))
        for command in ('run', 'probe', 'enforce-preview'):
            with self.subTest(command=command):
                self.assertEqual(self.invoke([command]), (5, 0, 1, ''))
        self.assertEqual(self.invoke(['probe', '--scheduled']), (2, 0, 0, ''))
