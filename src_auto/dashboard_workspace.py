"""Project-local Dashboard storage and read-only access to existing artifacts."""
import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .ai import _redact, _safe_url
from .offline_scope_picker import inspect_review_targets
from .target_review import review_target_selection
from .store import Store


_REPORT_SUFFIXES = frozenset(('.md', '.txt', '.json', '.html', '.log', '.xml'))
_REPORT_PREVIEW_CHARS = 65536
_REPORT_EXPORT_BYTES = 4 * 1024 * 1024
_REPORT_PAGE_SIZE = 30
_FINDING_PAGE_SIZE = 50
_REPORT_INVENTORY_TTL = 5
_QUEUE_STATES = frozenset(('candidate', 'triaged', 'confirmed', 'submission_ready', 'submitted', 'rejected'))


def safe_text(value, limit=262144):
    text = re.sub(r'\bsk-[A-Za-z0-9_-]{12,}\b', '[REDACTED]', str(value or ''))
    text = re.sub(r'(?im)^(.*(?:authorization|cookie|api[_-]?key|password|secret|token)[\"\s]*[:=]).*$', r'\1 [REDACTED]', text)
    text = re.sub(r'https?://[^\s<>"`]+', lambda m: _safe_url(m.group()), text)
    return _redact(text, limit)


class DashboardWorkspace:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.targets = self.root / 'config' / 'targets'
        self._inventory_lock = threading.Lock()
        self._inventory = None
        self._inventory_expires = 0

    def _report_inventory(self, refresh=False):
        with self._inventory_lock:
            if refresh or self._inventory is None or time.monotonic() >= self._inventory_expires:
                _, files, warnings = self._report_files()
                self._inventory = (files, warnings)
                self._inventory_expires = time.monotonic() + _REPORT_INVENTORY_TTL
            files, warnings = self._inventory
            return files, list(warnings)

    def _inside(self, path, root=None):
        resolved = Path(path).resolve()
        resolved.relative_to((root or self.root).resolve())
        return resolved

    def save_draft(self, value):
        fields = ('projectName', 'targetUrl', 'allowedHosts', 'allowedPorts', 'excludedPaths',
                  'windowStart', 'windowEnd', 'allowedMethods', 'concurrency', 'requestLimit', 'authorizationNote')
        if not isinstance(value, dict) or set(value) != set(fields):
            raise ValueError('draft_fields_invalid')
        if any(not isinstance(value[k], str) or len(value[k]) > 4000 for k in fields):
            raise ValueError('draft_value_invalid')
        value = {k: value[k].strip() for k in fields}
        if any(not value[k] for k in fields if k != 'excludedPaths'):
            raise ValueError('draft_required_fields')
        parsed = urlsplit(value['targetUrl'])
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('draft_url_invalid')
        hosts = [h.strip().lower() for h in value['allowedHosts'].split(',')]
        if not any(parsed.hostname.lower() == h or (h.startswith('*.') and parsed.hostname.lower().endswith(h[1:])) for h in hosts):
            raise ValueError('draft_host_outside_scope')
        ports = [int(p.strip()) for p in value['allowedPorts'].split(',')]
        if any(p < 1 or p > 65535 for p in ports) or (parsed.port or (443 if parsed.scheme == 'https' else 80)) not in ports:
            raise ValueError('draft_port_outside_scope')
        if datetime.fromisoformat(value['windowEnd']) <= datetime.fromisoformat(value['windowStart']):
            raise ValueError('draft_time_invalid')
        if not 1 <= int(value['concurrency']) <= 20 or not 1 <= int(value['requestLimit']) <= 100000:
            raise ValueError('draft_limits_invalid')
        methods = [m.strip().upper() for m in value['allowedMethods'].split(',')]
        if any(m not in ('GET', 'HEAD', 'OPTIONS', 'POST', 'PUT', 'PATCH', 'DELETE') for m in methods):
            raise ValueError('draft_methods_invalid')
        identity = 'dashboard-' + uuid.uuid4().hex
        target = self._inside(self.targets / identity)
        target.mkdir(parents=True, exist_ok=False)
        digest = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        result = dict(valid=True, id=identity, draft=value, normalizedUrl=value['targetUrl'],
                      scopeDigestSuffix='scope-' + digest, networkContact='none',
                      message='草稿已保存到项目目录，尚未确认授权', savedPath=target.relative_to(self.root).as_posix())
        candidate = dict(target_id=identity, allowed_hosts=hosts, allowed_ports=ports,
                         confirmed=False, allow_network_contact=False, draft=value)
        # Each save creates a new immutable revision; never overwrite a confirmed scope.
        for name, data in [('scope_candidate.yaml', candidate), ('draft.json', result)]:
            temporary = target / (name + '.tmp')
            with temporary.open('x', encoding='utf-8') as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(str(temporary), str(target / name))
        return result

    def list_drafts(self):
        if not self.targets.exists(): return []
        self._inside(self.targets)
        files = sorted(self.targets.glob('dashboard-*/draft.json'), key=lambda p: p.stat().st_mtime, reverse=True)
        results = []
        for path in files[:100]:
            path = self._inside(path, self.targets)
            if path.stat().st_size > 65536: continue
            item = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(item, dict) and isinstance(item.get('draft'), dict): results.append(item)
        return results

    def review_targets(self, relative='.'):
        selected = self._inside(self.targets / relative, self.targets)
        self._inside(selected)
        if not self.targets.exists(): return []
        results = []
        for entry in inspect_review_targets(selected, self.targets)[:100]:
            result = dict(name=entry.relative_name, status=entry.status, actionable=entry.actionable,
                          networkContact='none')
            if entry.actionable:
                review = review_target_selection(self.root, entry.scope_path, entry.plan_path)
                result['review'] = {
                    'status': review['status'], 'reason': safe_text(review['reason'], 500),
                    'targetCount': review.get('target_count', 0), 'network_contact': False}
            results.append(result)
        return results

    @staticmethod
    def _check_report_node(path):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 1024:
            raise ValueError('report_path_not_allowed')
        return info

    def _report_path(self, relative):
        if not isinstance(relative, str) or not relative.startswith('reports/'):
            raise ValueError('report_path_not_allowed')
        parts = relative.split('/')
        if len(parts) < 2 or any(part in ('', '.', '..') or any(c in part for c in ('\\', ':', '\0')) for part in parts):
            raise ValueError('report_path_not_allowed')
        path = self.root.joinpath(*parts)
        if path.suffix.lower() not in _REPORT_SUFFIXES:
            raise ValueError('report_path_not_allowed')
        for node in (path, *path.parents):
            if node == self.root:
                break
            info = self._check_report_node(node)
            if not (stat.S_ISREG(info.st_mode) if node == path else stat.S_ISDIR(info.st_mode)):
                raise ValueError('report_path_not_allowed')
        return path

    def _report_files(self):
        report_root = self.root / 'reports'
        files, warnings = [], []
        try:
            if not stat.S_ISDIR(self._check_report_node(report_root).st_mode):
                raise ValueError('report_path_not_allowed')
        except FileNotFoundError:
            return report_root, files, warnings
        def unreadable(_error=None):
            if not warnings:
                warnings.append('部分报告无法读取或路径不在允许范围')
        for directory, names, filenames in os.walk(report_root, topdown=True, followlinks=False, onerror=unreadable):
            current = Path(directory)
            safe_names = []
            for name in names:
                path = current / name
                try:
                    if not stat.S_ISDIR(self._check_report_node(path).st_mode):
                        unreadable()
                        continue
                    safe_names.append(name)
                except (OSError, ValueError):
                    unreadable()
            names[:] = safe_names
            for filename in filenames:
                path = current / filename
                if path.suffix.lower() not in _REPORT_SUFFIXES:
                    continue
                try:
                    self._report_path(path.relative_to(self.root).as_posix())
                    files.append((path.stat().st_mtime, path))
                except (OSError, ValueError):
                    unreadable()
        files.sort(key=lambda item: (-item[0], item[1].relative_to(self.root).as_posix()))
        return report_root, files, warnings

    def report_index(self, page, refresh=False):
        if type(page) is not int or not 1 <= page <= 100000:
            raise ValueError('report_page_invalid')
        files, warnings = self._report_inventory(refresh)
        start = (page - 1) * _REPORT_PAGE_SIZE
        items = []
        for modified, path in files[start:start + _REPORT_PAGE_SIZE]:
            relative = path.relative_to(self.root).as_posix()
            try:
                info = self._check_report_node(self._report_path(relative))
            except (OSError, ValueError):
                if not warnings:
                    warnings.append('部分报告无法读取或路径不在允许范围')
                continue
            items.append(dict(id=relative, name=safe_text(path.name, 200), relativePath=relative,
                              sizeBytes=info.st_size, modifiedAt=modified))
        return dict(items=items, page=page, pageSize=_REPORT_PAGE_SIZE, total=len(files), warnings=warnings)

    def artifact_summary(self):
        try:
            files, warnings = self._report_inventory()
            report_count = None if warnings else len(files)
        except (OSError, ValueError):
            report_count = None
        candidate_count = 0
        db = self._inside(self.root / 'data' / 'src_auto.sqlite3')
        if db.exists():
            connection = None
            try:
                connection = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)
                candidate_count = int(connection.execute('SELECT COUNT(*) FROM findings').fetchone()[0])
            except sqlite3.Error:
                candidate_count = None
            finally:
                if connection is not None:
                    connection.close()
        return dict(candidateCount=candidate_count, reportCount=report_count)

    def read_report(self, relative, preview=False):
        path = self._report_path(relative)
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(str(path), flags), 'rb') as stream:
            info = os.fstat(stream.fileno())
            current = self._check_report_node(self._report_path(relative))
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, current):
                raise ValueError('report_path_not_allowed')
            size = info.st_size
            limit = _REPORT_PREVIEW_CHARS * 4 + 4 if preview else _REPORT_EXPORT_BYTES
            if not preview and size > limit:
                raise ValueError('report_too_large')
            raw = stream.read(limit + 1)
        if not preview and len(raw) > limit:
            raise ValueError('report_too_large')
        content = raw.decode('utf-8-sig', errors='replace')
        truncated = preview and (len(raw) > limit or len(content) > _REPORT_PREVIEW_CHARS)
        content = safe_text(content, len(content) + 1)
        if truncated:
            content = content[:_REPORT_PREVIEW_CHARS] + '\n[预览已截断，可下载完整脱敏报告]'
        return dict(id=relative, name=safe_text(path.name, 200), relativePath=relative,
                    sizeBytes=size, content=content, redacted=True, truncated=truncated)

    def transition_finding(self, value):
        fields = {'fingerprint', 'expectedStatus', 'status', 'operator', 'reason'}
        if (not isinstance(value, dict) or set(value) != fields | {'expectedRevision'}
                or any(not isinstance(value[key], str) for key in fields)
                or type(value['expectedRevision']) is not int or value['expectedRevision'] < 0):
            raise ValueError('finding_transition_invalid')
        fingerprint = value['fingerprint']
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', fingerprint):
            raise ValueError('finding_transition_invalid')
        operator = safe_text(value['operator'].strip(), 80)
        reason = safe_text(value['reason'].strip(), 300)
        if not operator or not reason or len(value['operator']) > 80 or len(value['reason']) > 300:
            raise ValueError('finding_transition_invalid')
        database = self._inside(self.root / 'data' / 'src_auto.sqlite3')
        if not database.is_file():
            raise ValueError('finding_not_found')
        store = Store(database)
        try:
            status = store.transition_finding_status(fingerprint, value['status'], operator, reason,
                                                     value['expectedStatus'], value['expectedRevision'])
        finally:
            store.close()
        return {'status': status, 'networkContact': False}

    def artifacts(self, include_reports=True, queue_status=None, before_id=None):
        if before_id is not None and (type(before_id) is not int or not 0 <= before_id <= 2**53 - 1):
            raise ValueError('candidate_cursor_invalid')
        reports, findings, warnings = [], [], []
        next_cursor = None
        try:
            report_root, files, report_warnings = self._report_files() if include_reports else (None, [], [])
            warnings.extend(report_warnings)
        except ValueError:
            return dict(reports=[], findings=[], warnings=['报告目录是符号链接，已拒绝读取'])
        if files:
            for _, path in files[:30]:
                try:
                    relative = path.relative_to(self.root).as_posix()
                    reports.append(self.read_report(relative, preview=True))
                except (OSError, ValueError): warnings.append('部分报告无法读取或路径不在允许范围')
        db = self._inside(self.root / 'data' / 'src_auto.sqlite3')
        if db.exists():
            connection = None
            try:
                connection = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)
                connection.row_factory = sqlite3.Row
                columns = {info[1] for info in connection.execute('PRAGMA table_info(findings)')}
                optional = ('vuln_type', 'cwe', 'cvss', 'confidence', 'parameter', 'sources_json')
                selected = ['id', 'title', 'url', 'severity', 'evidence', 'run_id', 'status', 'fingerprint']
                if 'triage_json' in columns:
                    selected.append('triage_json')
                if 'review_revision' in columns:
                    selected.extend((
                        'review_revision',
                        '(SELECT event_json FROM finding_review_events AS e WHERE e.fingerprint=findings.fingerprint '
                        'AND e.revision=findings.review_revision) AS review_event',
                    ))
                selected += [name for name in optional if name in columns]
                conditions, values = [], []
                if queue_status:
                    conditions.append('status=?')
                    values.append(queue_status)
                if before_id:
                    conditions.append('id<?')
                    values.append(before_id)
                where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
                limit = _FINDING_PAGE_SIZE + 1 if before_id is not None else 100
                query = 'SELECT ' + ','.join(selected) + ' FROM findings' + where + ' ORDER BY id DESC LIMIT ?'
                rows = connection.execute(query, (*values, limit)).fetchall()
                if before_id is not None and len(rows) > _FINDING_PAGE_SIZE:
                    rows = rows[:_FINDING_PAGE_SIZE]
                    next_cursor = rows[-1]['id']
                for row in rows:
                    severity = row['severity'] if row['severity'] in ('high', 'medium', 'low', 'info') else 'info'
                    current_status = str(row['status'] or 'candidate')
                    if current_status not in _QUEUE_STATES:
                        current_status = 'candidate'
                    if current_status in ('confirmed', 'submission_ready', 'submitted'):
                        state = '已确认'
                    elif current_status == 'rejected':
                        state = '已驳回'
                    else:
                        state = '待人工复核'
                    sources = []
                    if 'sources_json' in columns:
                        try:
                            raw_sources = json.loads(row['sources_json'] or '[]')
                        except (ValueError, TypeError):
                            raw_sources = []
                        for source in raw_sources if isinstance(raw_sources, list) else []:
                            if isinstance(source, dict) and source.get('scanner'):
                                sources.append(dict(scanner=safe_text(source.get('scanner'), 80),
                                                    templateId=safe_text(source.get('template_id'), 120)))
                    cvss = row['cvss'] if 'cvss' in columns else None
                    confidence = row['confidence'] if 'confidence' in columns else None
                    last_review = None
                    review_revision = row['review_revision'] if 'review_revision' in columns else 0
                    if 'review_revision' in columns or 'triage_json' in columns:
                        try:
                            if 'review_revision' in columns:
                                event = json.loads(row['review_event'] or 'null')
                            else:
                                triage = json.loads(row['triage_json'] or '{}')
                                history = Store.legacy_review_events(triage) if isinstance(triage, dict) else []
                                review_revision = len(history)
                                event = history[-1] if history else None
                            if isinstance(event, dict):
                                last_review = {key: safe_text(event.get(key), 300) for key in ('operator', 'note', 'at', 'from', 'to')}
                        except (ValueError, TypeError):
                            pass
                    findings.append(dict(id=str(row['id']), title=safe_text(row['title'], 300), url=_safe_url(row['url']), severity=severity,
                                         source='历史运行 ' + safe_text(row['run_id'], 100), state=state,
                                         summary='从本地结果数据库读取，不代表本次靶场启动发现的漏洞',
                                         evidence=safe_text(row['evidence'], 2000), prerequisites=[], impact='需人工复核',
                                         queueStatus=current_status,
                                         reviewRevision=review_revision,
                                         queueActions=sorted(Store._FINDING_QUEUE.get(current_status, ())),
                                         lastReview=last_review,
                                         vulnType=safe_text(row['vuln_type'], 80) if 'vuln_type' in columns else '',
                                         cwe=safe_text(row['cwe'], 80) if 'cwe' in columns else '',
                                         cvss=float(cvss) if cvss is not None else None,
                                         confidence=float(confidence) if confidence is not None else None,
                                         parameter=safe_text(row['parameter'], 300) if 'parameter' in columns else '',
                                         sources=sources,
                                         fingerprint=safe_text(row['fingerprint'], 128)))
            except sqlite3.Error: warnings.append('结果数据库暂时不可读，请稍后刷新')
            finally:
                if connection is not None: connection.close()
        result = dict(reports=reports, findings=findings, warnings=warnings)
        if before_id is not None:
            result['nextCursor'] = next_cursor
        return result
