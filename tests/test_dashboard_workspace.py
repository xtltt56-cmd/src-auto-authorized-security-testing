import tempfile
import unittest
from pathlib import Path

from src_auto.dashboard_workspace import DashboardWorkspace
from src_auto.store import Store


def draft():
    return dict(projectName='测试项目', targetUrl='https://example.com/app',
                allowedHosts='example.com', allowedPorts='443', excludedPaths='/admin',
                windowStart='2026-09-12T10:00', windowEnd='2026-09-12T11:00',
                allowedMethods='GET, HEAD', concurrency='1', requestLimit='100', authorizationNote='规则编号')


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = DashboardWorkspace(self.root)

    def tearDown(self): self.temp.cleanup()

    def test_draft_survives_reload_without_granting_authorization(self):
        saved = self.workspace.save_draft(draft())
        loaded = DashboardWorkspace(self.root).list_drafts()
        self.assertEqual(loaded[0]['id'], saved['id'])
        self.assertEqual(loaded[0]['draft'], draft())
        entries = self.workspace.review_targets()
        self.assertEqual(entries[0]['status'], 'candidate_only')
        self.assertFalse(entries[0]['actionable'])
        self.assertFalse(list(self.root.rglob('scope_confirmed.yaml')))

    def test_url_port_must_match_allowed_ports(self):
        value = draft(); value['allowedPorts'] = '80'
        with self.assertRaises(ValueError): self.workspace.save_draft(value)

    def test_reports_are_real_bounded_text_and_secrets_redacted(self):
        (self.root / 'reports').mkdir()
        fake_key = 'sk-or-v1-' + '12345678901234567890'
        (self.root / 'reports' / 'sample.md').write_text(
            '结果\nAuthorization: Bearer test-secret\n' + fake_key,
            encoding='utf-8',
        )
        content = self.workspace.artifacts()['reports'][0]['content']
        self.assertIn('结果', content)
        self.assertNotIn('test-secret', content)
        self.assertNotIn('12345678901234567890', content)

    def test_nested_reports_are_listed_with_clickable_content(self):
        nested = self.root / 'reports' / 'local' / 'juice-shop'
        nested.mkdir(parents=True)
        (nested / 'validation.json').write_text(
            '{"target":"127.0.0.1:3000","result":"nested-report-visible"}',
            encoding='utf-8',
        )

        reports = self.workspace.artifacts()['reports']

        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]['relativePath'], 'reports/local/juice-shop/validation.json')
        self.assertIn('nested-report-visible', reports[0]['content'])

    def test_truncated_preview_has_a_complete_redacted_download(self):
        (self.root / 'reports').mkdir()
        tail = 'TAIL-MARKER-FOR-COMPLETE-DOWNLOAD'
        secret = 'sk-' + 'a' * 24
        (self.root / 'reports' / 'long.md').write_text('x' * 70000 + '\n' + secret + '\n' + tail, encoding='utf-8')

        preview = self.workspace.artifacts()['reports'][0]
        complete = self.workspace.read_report(preview['id'])

        self.assertTrue(preview['truncated'])
        self.assertNotIn(tail, preview['content'])
        self.assertIn(tail, complete['content'])
        self.assertNotIn(secret, complete['content'])

    def test_artifact_summary_matches_the_visible_bounded_queues(self):
        (self.root / 'reports').mkdir()
        (self.root / 'reports' / 'one.md').write_text('one', encoding='utf-8')
        store = Store(self.root / 'data' / 'src_auto.sqlite3')
        try:
            run_id = store.create_run('local', 'scope', 'local')
            store.insert_finding({'run_id': run_id, 'title': 'candidate', 'url': 'http://127.0.0.1/', 'severity': 'low'})
        finally:
            store.close()

        self.assertEqual(self.workspace.artifact_summary(), {'candidateCount': 1, 'reportCount': 1})

    def test_candidate_cursor_reaches_old_rows_when_new_rows_arrive(self):
        store = Store(self.root / 'data' / 'src_auto.sqlite3')
        try:
            for index in range(101):
                store.insert_finding({'title': 'fixture %s' % index})
            first = self.workspace.artifacts(False, 'candidate', before_id=0)
            store.insert_finding({'title': 'new fixture'})
            second = self.workspace.artifacts(False, 'candidate', before_id=first['nextCursor'])
            last = self.workspace.artifacts(False, 'candidate', before_id=second['nextCursor'])
        finally:
            store.close()
        ids = [int(row['id']) for page in (first, second, last) for row in page['findings']]
        self.assertEqual(ids, list(range(101, 0, -1)))
        self.assertIsNone(last['nextCursor'])

    def test_report_inventory_is_reused_and_explicit_refresh_finds_new_file(self):
        reports = self.root / 'reports'
        reports.mkdir()
        (reports / 'old.md').write_text('old', encoding='utf-8')
        self.assertEqual(self.workspace.report_index(1)['total'], 1)
        (reports / 'new.md').write_text('new', encoding='utf-8')
        self.assertEqual(self.workspace.artifact_summary()['reportCount'], 1)
        self.assertEqual(self.workspace.report_index(1, refresh=True)['total'], 2)

    def test_review_rejects_path_traversal(self):
        with self.assertRaises(ValueError): self.workspace.review_targets('../')

    def test_candidate_scope_url_is_minimal_and_redacted(self):
        store = Store(self.root / 'data' / 'src_auto.sqlite3')
        try:
            run_id = store.create_run('local', 'scope', 'local')
            store.insert_finding({'run_id': run_id, 'title': 'candidate', 'url': 'http://user:password@127.0.0.1:8084/orders?token=secret', 'severity': 'low'})
        finally: store.close()
        self.assertEqual(self.workspace.artifacts()['findings'][0]['url'], 'http://127.0.0.1:8084/orders')

    def test_artifacts_surface_queue_status_and_enriched_fields(self):
        store = Store(self.root / 'data' / 'src_auto.sqlite3')
        try:
            run_id = store.create_run('local', 'scope', 'local')
            base = {'run_id': run_id, 'title': 'Reflected XSS', 'url': 'http://127.0.0.1:8084/search',
                    'parameter': 'q', 'vuln_type': 'xss', 'severity': 'high', 'confidence': 0.8,
                    'evidence': 'reflected', 'cwe': 'CWE-79', 'cvss': 6.1}
            fp = store.insert_candidate(dict(base, scanner='zap', template_id='10016')).fingerprint
            store.insert_candidate(dict(base, scanner='nuclei', template_id='xss-reflected'))
            store.transition_finding_status(fp, 'triaged')
            store.transition_finding_status(fp, 'confirmed', operator='analyst')
        finally:
            store.close()
        finding = self.workspace.artifacts()['findings'][0]
        self.assertEqual(finding['queueStatus'], 'confirmed')
        self.assertEqual(finding['state'], '已确认')
        self.assertEqual(finding['vulnType'], 'xss')
        self.assertEqual(finding['cwe'], 'CWE-79')
        self.assertEqual(finding['cvss'], 6.1)
        self.assertEqual(finding['parameter'], 'q')
        self.assertEqual({s['scanner'] for s in finding['sources']}, {'zap', 'nuclei'})
        self.assertTrue(finding['fingerprint'])

    def test_artifacts_legacy_finding_defaults_to_candidate(self):
        store = Store(self.root / 'data' / 'src_auto.sqlite3')
        try:
            run_id = store.create_run('local', 'scope', 'local')
            store.insert_finding({'run_id': run_id, 'title': 'legacy', 'url': 'http://127.0.0.1/', 'severity': 'low'})
        finally:
            store.close()
        finding = self.workspace.artifacts()['findings'][0]
        self.assertEqual(finding['queueStatus'], 'candidate')
        self.assertEqual(finding['state'], '待人工复核')

    def test_report_symlink_is_never_followed(self):
        outside = self.root / 'private.txt'
        outside.write_text('do-not-read', encoding='utf-8')
        (self.root / 'reports').mkdir()
        link = self.root / 'reports' / 'linked.md'
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('当前 Windows 权限不允许创建符号链接')
        result = self.workspace.artifacts()
        self.assertEqual(result['reports'], [])
        self.assertTrue(result['warnings'])

    def test_report_archive_counts_and_reads_past_first_page(self):
        import os
        reports = self.root / 'reports'
        reports.mkdir()
        for index in range(31):
            path = reports / ('报告 %02d.md' % index)
            path.write_text('历史正文 ' + str(index), encoding='utf-8')
            os.utime(path, (1700000000 + index,) * 2)
        first = self.workspace.report_index(1)
        second = self.workspace.report_index(2)
        self.assertEqual((first['total'], len(first['items']), len(second['items'])), (31, 30, 1))
        self.assertNotIn('content', second['items'][0])
        self.assertEqual(self.workspace.artifact_summary()['reportCount'], 31)
        self.assertEqual(self.workspace.read_report(second['items'][0]['id'], preview=True)['content'], '历史正文 0')
