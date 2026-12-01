"""Local asset registration and aggregate-only defensive reports."""

import json
import os
import re
import stat
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from .dashboard_workspace import DashboardWorkspace, safe_text
from .defense import DefenseAsset
from .log_analysis import parse_defensive_lines, summarize_defensive_events


_LOG_BYTES = 8 * 1024 * 1024
_LINE_BYTES = 64 * 1024
_LOG_NAME = re.compile(r'[^\\/:*?"<>|\x00-\x1f]{1,154}\.jsonl', re.IGNORECASE)


class DashboardDefense:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self._asset_lock = threading.Lock()

    def _directory(self, *parts):
        path = self.root
        for part in parts:
            path = path / part
            path.mkdir(exist_ok=True)
            if not stat.S_ISDIR(DashboardWorkspace._check_report_node(path).st_mode):
                raise ValueError('defense_path_invalid')
        return path

    @staticmethod
    @contextmanager
    def _open(path, maximum):
        info = DashboardWorkspace._check_report_node(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError('defense_file_invalid')
        if not stat.S_ISDIR(DashboardWorkspace._check_report_node(path.parent).st_mode):
            raise ValueError('defense_path_invalid')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(str(path), flags), 'rb') as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError('defense_path_invalid')
            yield stream

    @classmethod
    def _read(cls, path, maximum):
        with cls._open(path, maximum) as stream:
            value = stream.read(maximum + 1)
        if len(value) > maximum:
            raise ValueError('defense_file_invalid')
        return value.decode('utf-8-sig')

    @classmethod
    def _log_lines(cls, path):
        with cls._open(path, _LOG_BYTES) as stream:
            consumed = 0
            first = True
            while True:
                line = stream.readline(min(_LINE_BYTES + 1, _LOG_BYTES - consumed + 1))
                if not line:
                    return
                consumed += len(line)
                if consumed > _LOG_BYTES:
                    raise ValueError('defense_file_invalid')
                if len(line) > _LINE_BYTES:
                    while line and not line.endswith(b'\n'):
                        line = stream.readline(min(_LINE_BYTES + 1, _LOG_BYTES - consumed + 1))
                        consumed += len(line)
                        if consumed > _LOG_BYTES:
                            raise ValueError('defense_file_invalid')
                    yield None
                else:
                    yield line.decode('utf-8-sig' if first else 'utf-8')
                first = False

    @staticmethod
    def _write(path, document, replace=False):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=str(path.parent),
                                             suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(document, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            if replace:
                os.replace(str(temporary), str(path))
            else:
                os.link(str(temporary), str(path))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _asset_path(self, identity):
        if not isinstance(identity, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', identity):
            raise ValueError('invalid_asset_id')
        return self._directory('data', 'defense') / (identity + '.json')

    @staticmethod
    def _asset_result(document):
        return dict(assetId=document['asset_id'], domain=document['domain'],
                    authorizationSource=safe_text(document['authorization_source'], 300),
                    confirmedOwned=document['confirmed_owned'], revision=document.get('revision', 0),
                    networkContact=False)

    def catalog(self):
        assets, logs = [], []
        for path in sorted(self._directory('data', 'defense').glob('*.json')):
            try:
                value = json.loads(self._read(self._asset_path(path.stem), 4096))
                asset = DefenseAsset.from_mapping(value)
                if asset.asset_id == path.stem:
                    assets.append(self._asset_result(value))
            except (OSError, ValueError, TypeError, KeyError):
                continue
        for path in sorted(self._directory('logs').iterdir()):
            if not _LOG_NAME.fullmatch(path.name) or safe_text(path.name, 160) != path.name:
                continue
            try:
                info = DashboardWorkspace._check_report_node(path)
                if stat.S_ISREG(info.st_mode) and info.st_size <= _LOG_BYTES:
                    logs.append(dict(name=path.name, sizeBytes=info.st_size))
            except (OSError, ValueError):
                continue
        return {'assets': assets, 'logs': logs}

    def register(self, value):
        fields = {'asset_id', 'domain', 'authorization_source', 'confirmed_owned'}
        if (set(value) not in (fields, fields | {'expectedRevision'}) or type(value['confirmed_owned']) is not bool or
                any(not isinstance(value[k], str) or len(value[k]) > 300 for k in fields - {'confirmed_owned'})):
            raise ValueError('defense_registration_invalid')
        editing = 'expectedRevision' in value
        expected = value.get('expectedRevision')
        if editing and (type(expected) is not int or expected < 0):
            raise ValueError('defense_registration_invalid')
        asset = DefenseAsset.from_mapping(value)
        document = dict(asset_id=asset.asset_id, domain=asset.domain,
                        authorization_source=safe_text(asset.authorization_source, 300),
                        confirmed_owned=asset.confirmed_owned and bool(asset.authorization_source),
                        allow_automated_observation=False, revision=0)
        path = self._asset_path(asset.asset_id)
        with self._asset_lock:
            if editing:
                current = json.loads(self._read(path, 4096))
                if current.get('revision', 0) != expected:
                    raise ValueError('defense_asset_changed')
                document['revision'] = expected + 1
            self._write(path, document, replace=editing)
        return self._asset_result(document)

    def report(self, value):
        if set(value) != {'assetId', 'logName'}:
            raise ValueError('defense_report_invalid')
        asset_path = self._asset_path(value['assetId'])
        asset = DefenseAsset.from_mapping(json.loads(self._read(asset_path, 4096)))
        name = value['logName']
        if not isinstance(name, str) or not _LOG_NAME.fullmatch(name):
            raise ValueError('defense_log_name_invalid')
        source = self._directory('logs') / name
        counts = {}
        events = parse_defensive_lines(self._log_lines(source), max_events=10000, counts=counts)
        if not events:
            raise ValueError('defense_log_no_records')
        summary = summarize_defensive_events(events)
        # Reports retain aggregate metadata only.
        for field in ('top_paths', 'top_client_fingerprints'):
            summary.pop(field, None)
        summary['truncated'] = counts['omitted'] > 0
        summary['read_count'] = counts['read']
        summary['skipped_count'] = counts['skipped']
        summary['omitted_count'] = counts['omitted']
        summary['privacy'] = '只保留汇总计数与建议'
        report = dict(kind='offline_defense_report', assetId=asset.asset_id, domain=asset.domain,
                      authorizationStatus='confirmed_owned' if asset.confirmed_owned else 'pending',
                      summary=summary, networkContact=False)
        path = self._directory('reports', 'defense') / ('defense-' + uuid.uuid4().hex + '.json')
        self._write(path, report)
        return {'reportId': path.relative_to(self.root).as_posix(), 'eventCount': summary['event_count'],
                'skippedCount': counts['skipped'], 'omittedCount': counts['omitted'],
                'truncated': summary['truncated'], 'networkContact': False}
