"""Consistent local SQLite snapshots and recovery copies."""

import os
import re
import sqlite3
import stat
import tempfile
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


_BACKUP_NAME = re.compile(r'(?:manual|pre-review)-\d{8}T\d{6}Z-[0-9a-f]{12}\.sqlite3')


def _check_local_path(path: Path) -> None:
    # Windows 8.3 aliases can resolve to a different spelling without crossing a link.
    for node in (path, *path.parents):
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
            raise ValueError('review_database_link_not_allowed')


def _copy_database(source: Path, destination: Path) -> Path:
    _check_local_path(source)
    _check_local_path(destination.parent)
    if not source.is_file():
        raise ValueError('review_database_not_available')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    deadline = time.monotonic() + 30

    def check_deadline(_status, _remaining, _total):
        if time.monotonic() >= deadline:
            raise TimeoutError('review_database_snapshot_timeout')

    try:
        with tempfile.NamedTemporaryFile(dir=str(destination.parent), suffix='.sqlite3.tmp', delete=False) as file:
            temporary = Path(file.name)
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=5)) as original:
            with closing(sqlite3.connect(str(temporary))) as copy:
                original.backup(copy, pages=128, progress=check_deadline)
                if copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise ValueError('review_database_integrity_failed')
        with temporary.open('rb+') as stream:
            os.fsync(stream.fileno())
        os.link(str(temporary), str(destination))
        return destination
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def create_backup(database: Path, pre_migration: bool = False) -> Path:
    database = Path(os.path.abspath(str(database)))
    prefix = 'pre-review' if pre_migration else 'manual'
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    name = '{}-{}-{}.sqlite3'.format(prefix, timestamp, uuid.uuid4().hex[:12])
    return _copy_database(database, database.parent / 'backups' / name)


def restore_copy(database: Path, backup_name: str) -> Path:
    if not _BACKUP_NAME.fullmatch(backup_name):
        raise ValueError('review_backup_name_invalid')
    data_dir = Path(os.path.abspath(str(database))).parent
    source = data_dir / 'backups' / backup_name
    destination = data_dir / 'recovery' / Path(backup_name).stem / database.name
    return _copy_database(source, destination)
