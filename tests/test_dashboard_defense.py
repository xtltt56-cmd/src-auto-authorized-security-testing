import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src_auto.dashboard_defense import DashboardDefense
from src_auto.dashboard_workspace import DashboardWorkspace
from src_auto.store import Store


class OfflineDefenseTests(unittest.TestCase):
    def test_failed_publication_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            service = DashboardDefense(root)
            form = dict(asset_id='asset', domain='example.com', authorization_source='inventory', confirmed_owned=True)
            with patch('src_auto.dashboard_defense.os.link', side_effect=PermissionError('fixture write failure')):
                with self.assertRaises(PermissionError):
                    service.register(form)
            self.assertEqual(list((root / 'data/defense').iterdir()), [])

    def test_exact_log_limit_does_not_report_truncation(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            service = DashboardDefense(root)
            service.register(dict(asset_id='asset', domain='example.com',
                                  authorization_source='inventory', confirmed_owned=True))
            (root / 'logs').mkdir()
            log = root / 'logs/fixture.jsonl'
            for extra in (0, 2):
                log.write_text('{"status":200}\n' * (10000 + extra) + 'malformed\n', encoding='utf-8')
                result = service.report({'assetId': 'asset', 'logName': log.name})
                self.assertEqual(result['eventCount'], 10000)
                self.assertEqual(result['truncated'], extra > 0)
                self.assertEqual(result['skippedCount'], 1)
                self.assertEqual(result['omittedCount'], extra)

    def test_catalog_reloads_saved_asset_and_failed_edit_preserves_revision(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            asset = dict(asset_id='asset', domain='example.com', authorization_source='inventory', confirmed_owned=True)
            DashboardDefense(root).register(asset)
            service = DashboardDefense(root)
            (root / 'logs').mkdir()
            (root / 'logs' / '本地.jsonl').write_text('{"status":200}\n', encoding='utf-8')
            initial = service.catalog()
            self.assertEqual(initial['assets'][0]['revision'], 0)
            self.assertEqual(initial['logs'][0]['name'], '本地.jsonl')
            change = dict(asset, authorization_source='updated', expectedRevision=0)
            with patch('src_auto.dashboard_defense.os.replace', side_effect=PermissionError('fixture write failure')):
                with self.assertRaises(PermissionError):
                    service.register(change)
            self.assertEqual(service.catalog(), initial)
            self.assertEqual(service.register(change)['revision'], 1)
            with self.assertRaisesRegex(ValueError, 'defense_asset_changed'):
                service.register(change)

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
            request = dict(fingerprint=finding['fingerprint'], expectedStatus='candidate', expectedRevision=0, status='triaged',
                           operator='reviewer', reason='复核已记录')
            self.assertEqual(workspace.transition_finding(request)['status'], 'triaged')
            with self.assertRaisesRegex(ValueError, 'finding_status_changed'):
                workspace.transition_finding(request)
            self.assertEqual(workspace.artifacts(False, 'candidate')['findings'], [])
            reviewed = workspace.artifacts(False, 'triaged')['findings'][0]
            self.assertEqual(reviewed['reviewRevision'], 1)
            self.assertEqual(reviewed['lastReview']['note'], '复核已记录')
