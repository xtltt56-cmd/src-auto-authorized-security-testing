"""Local asset registration and aggregate-only defensive reports."""

import json
import os
import re
import stat
import uuid
from pathlib import Path

from .dashboard_workspace import DashboardWorkspace, safe_text
from .defense import DefenseAsset
from .log_analysis import parse_defensive_lines, summarize_defensive_events


class DashboardDefense:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def _directory(self, *parts):
        path = self.root
        for part in parts:
            path = path / part
            path.mkdir(exist_ok=True)
            if not stat.S_ISDIR(DashboardWorkspace._check_report_node(path).st_mode):
                raise ValueError('defense_path_invalid')
        return path

    @staticmethod
    def _read(path, maximum):
        info = DashboardWorkspace._check_report_node(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError('defense_file_invalid')
        if not stat.S_ISDIR(DashboardWorkspace._check_report_node(path.parent).st_mode):
            raise ValueError('defense_path_invalid')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(str(path), flags), 'rb') as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError('defense_path_invalid')
            value = stream.read(maximum + 1)
        if len(value) > maximum:
            raise ValueError('defense_file_invalid')
        return value.decode('utf-8-sig')

    def _asset_path(self, identity):
        if not isinstance(identity, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', identity):
            raise ValueError('invalid_asset_id')
        return self._directory('data', 'defense') / (identity + '.json')

    def register(self, value):
        fields = {'asset_id', 'domain', 'authorization_source', 'confirmed_owned'}
        if (set(value) != fields or type(value['confirmed_owned']) is not bool or
                any(not isinstance(value[k], str) or len(value[k]) > 300 for k in fields - {'confirmed_owned'})):
            raise ValueError('defense_registration_invalid')
        asset = DefenseAsset.from_mapping(value)
        document = dict(asset_id=asset.asset_id, domain=asset.domain,
                        authorization_source=safe_text(asset.authorization_source, 300),
                        confirmed_owned=asset.confirmed_owned and bool(asset.authorization_source),
                        allow_automated_observation=False)
        with self._asset_path(asset.asset_id).open('x', encoding='utf-8') as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
        return {'assetId': asset.asset_id, 'domain': asset.domain, 'confirmedOwned': document['confirmed_owned'],
                'networkContact': False}

    def report(self, value):
        if set(value) != {'assetId', 'logName'}:
            raise ValueError('defense_report_invalid')
        asset_path = self._asset_path(value['assetId'])
        asset = DefenseAsset.from_mapping(json.loads(self._read(asset_path, 4096)))
        name = value['logName']
        if (not isinstance(name, str) or len(name) > 160 or
                not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.jsonl', name, re.IGNORECASE)):
            raise ValueError('defense_log_name_invalid')
        source = self._directory('logs') / name
        content = self._read(source, 8 * 1024 * 1024)
        events = parse_defensive_lines(content.splitlines(), max_events=10000)
        if not events:
            raise ValueError('defense_log_no_records')
        summary = summarize_defensive_events(events)
        # Reports retain aggregate metadata only.
        for field in ('top_paths', 'top_client_fingerprints'):
            summary.pop(field, None)
        summary['truncated'] = len(events) == 10000
        summary['privacy'] = '只保留汇总计数与建议'
        report = dict(kind='offline_defense_report', assetId=asset.asset_id, domain=asset.domain,
                      authorizationStatus='confirmed_owned' if asset.confirmed_owned else 'pending',
                      summary=summary, networkContact=False)
        path = self._directory('reports', 'defense') / ('defense-' + uuid.uuid4().hex + '.json')
        with path.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
        return {'reportId': path.relative_to(self.root).as_posix(), 'eventCount': summary['event_count'],
                'truncated': summary['truncated'], 'networkContact': False}
