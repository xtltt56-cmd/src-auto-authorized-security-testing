import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src_auto.review_database_backup import create_backup, restore_copy
from src_auto.store import Store


class ReviewDatabaseBackupTests(unittest.TestCase):
    def test_backup_rejects_reparse_point_in_database_parent(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / 'data' / 'src_auto.sqlite3'
            with closing(Store(database)):
                original = Path.lstat

                def identify_fixture_junction(path):
                    if path == database.parent:
                        return SimpleNamespace(st_mode=stat.S_IFDIR,
                                               st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    return original(path)

                with patch.object(Path, 'lstat', identify_fixture_junction):
                    with self.assertRaisesRegex(ValueError, 'review_database_link_not_allowed'):
                        create_backup(database)

    def test_restore_creates_isolated_consistent_copy_and_keeps_live_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / 'data' / 'src_auto.sqlite3'
            store = Store(database)
            try:
                store.insert_finding({'title': 'old fixture'})
                backup = create_backup(database)
                store.insert_finding({'title': 'new fixture'})
                recovered = restore_copy(database, backup.name)
                with closing(sqlite3.connect(str(recovered))) as connection:
                    self.assertEqual(connection.execute('SELECT title FROM findings').fetchall(), [('old fixture',)])
                self.assertEqual(len(store.list_findings()), 2)
                with self.assertRaises(ValueError):
                    restore_copy(database, '../' + backup.name)
            finally:
                store.close()

    def test_first_upgrade_backs_up_legacy_schema_before_review_migration(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / 'src_auto.sqlite3'
            connection = sqlite3.connect(str(database))
            try:
                with connection:
                    connection.execute('CREATE TABLE findings (id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE, '
                                       'run_id TEXT NOT NULL, status TEXT NOT NULL, triage_json TEXT NOT NULL, '
                                       'first_seen TEXT NOT NULL, last_seen TEXT NOT NULL)')
            finally:
                connection.close()
            store = Store(database)
            store.close()
            backups = list((database.parent / 'backups').glob('pre-review-*.sqlite3'))
            self.assertEqual(len(backups), 1)
            archived = sqlite3.connect(str(backups[0]))
            try:
                self.assertNotIn('review_revision', [row[1] for row in archived.execute('PRAGMA table_info(findings)')])
            finally:
                archived.close()
            reopened = Store(database)
            reopened.close()
            self.assertEqual(list((database.parent / 'backups').glob('pre-review-*.sqlite3')), backups)
