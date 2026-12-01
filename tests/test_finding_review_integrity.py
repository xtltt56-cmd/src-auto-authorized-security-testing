import json
import sqlite3
import unittest
from pathlib import Path

from src_auto.store import Store


class FindingReviewIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(':memory:'))
        self.addCleanup(self.store.close)
        self.fingerprint = self.store.insert_finding({'title': '合成复核样本'}).fingerprint

    def test_suggestions_preserve_review_decisions_and_observation_time(self):
        self.store.transition_finding_status(self.fingerprint, 'triaged', 'reviewer', 'first')
        self.store.transition_finding_status(self.fingerprint, 'confirmed', 'reviewer', 'second')
        before = self.store.list_findings()[0]
        self.store.update_finding_triage(self.fingerprint, {'summary': 'suggestion', 'queue': {'note': 'untrusted'}})
        self.store._migrate_findings()
        after = self.store.list_findings()[0]
        self.assertEqual(after['status'], 'confirmed')
        self.assertEqual(after['review_revision'], 2)
        self.assertEqual(after['last_seen'], before['last_seen'])
        self.assertEqual(after['triage']['summary'], 'suggestion')
        self.assertEqual(after['triage']['queue']['note'], 'second')
        self.assertEqual([event['note'] for event in after['triage']['queue_history']], ['first', 'second'])

    def test_old_form_rejected_even_if_status_returns_to_candidate(self):
        self.store.transition_finding_status(self.fingerprint, 'triaged', 'reviewer', 'first')
        self.store.transition_finding_status(self.fingerprint, 'candidate', 'reviewer', 'reopened')
        with self.assertRaisesRegex(ValueError, 'finding_status_changed'):
            self.store.transition_finding_status(self.fingerprint, 'triaged', 'reviewer', 'stale',
                                                 expected_status='candidate', expected_revision=0)

    def test_migration_imports_only_available_legacy_events_once(self):
        event = {'from': 'candidate', 'to': 'triaged', 'operator': 'legacy', 'note': 'legacy', 'at': 'old'}
        legacy = Store.__new__(Store)
        legacy.conn = sqlite3.connect(':memory:')
        legacy.conn.row_factory = sqlite3.Row
        self.addCleanup(legacy.close)
        with legacy.conn:
            legacy.conn.execute('CREATE TABLE findings (id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE, '
                                'status TEXT NOT NULL, triage_json TEXT NOT NULL)')
            legacy.conn.execute('INSERT INTO findings VALUES(1,?,?,?)',
                                (self.fingerprint, 'triaged', json.dumps({'queue': event, 'queue_history': [event]})))
        legacy._migrate_findings()
        legacy._migrate_findings()
        finding = legacy.list_findings()[0]
        self.assertEqual(finding['review_revision'], 1)
        self.assertEqual(finding['triage']['queue_history'], [event])
        self.assertEqual(finding['status'], 'triaged')
