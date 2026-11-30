import json
import tempfile
import unittest
from pathlib import Path

from src_auto.dashboard_defense import DashboardDefense
from src_auto.dashboard_workspace import DashboardWorkspace
from src_auto.store import Store


class OfflineDefenseTests(unittest.TestCase):
    def test_register_and_report_persist_aggregate_only(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            service = DashboardDefense(root)
            form = dict(asset_id='my-site', domain='example.com',
                        authorization_source='内部资产记录', confirmed_owned=True)
            self.assertTrue(service.register(form)['confirmedOwned'])
            with self.assertRaises(FileExistsError):
                service.register(form)
            (root / 'logs').mkdir()
            (root / 'logs' / 'check.jsonl').write_text(
                '{"status":403,"ip":"192.0.2.41","url":"/private-name?private-marker=1","event_type":"alert"}\n',
                encoding='utf-8')
            result = service.report({'assetId': 'my-site', 'logName': 'check.jsonl'})
            self.assertEqual(result['eventCount'], 1)
            body = DashboardWorkspace(root).read_report(result['reportId'])['content']
            self.assertEqual(json.loads(body)['summary']['status_classes'], {'4xx': 1})
            for value in ('192.0.2.41', 'private-name', 'private-marker'):
                self.assertNotIn(value, body)

    def test_candidate_transition_conflict_and_filtered_audit(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            store = Store(root / 'data' / 'src_auto.sqlite3')
            try:
                run = store.create_run('local', 'scope', 'local')
                store.insert_finding({'run_id': run, 'title': 'local', 'url': 'http://127.0.0.1/',
                                      'severity': 'low', 'fingerprint': 'local-finding'})
                finding = store.list_findings()[0]
            finally:
                store.close()
            workspace = DashboardWorkspace(root)
            request = dict(fingerprint=finding['fingerprint'], expectedStatus='candidate', status='triaged',
                           operator='reviewer', reason='复核已记录')
            self.assertEqual(workspace.transition_finding(request)['status'], 'triaged')
            with self.assertRaisesRegex(ValueError, 'finding_status_changed'):
                workspace.transition_finding(request)
            self.assertEqual(workspace.artifacts(False, 'candidate')['findings'], [])
            reviewed = workspace.artifacts(False, 'triaged')['findings'][0]
            self.assertEqual(reviewed['lastReview']['note'], '复核已记录')
