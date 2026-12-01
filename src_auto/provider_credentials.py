"""Read PowerShell SecureString DPAPI files only for a pinned official endpoint.

Callers must check per-session consent before calling this function. No secret
is logged, returned to HTTP clients, or written to process environment variables.
"""

import json
import os
import re
import tempfile
from pathlib import Path
from urllib.request import HTTPRedirectHandler

from .session_vault import _dpapi_protect, _dpapi_unprotect

OFFICIAL_ENDPOINTS = {
    'deepseek': 'https://api.deepseek.com/chat/completions',
    'zhipu': 'https://open.bigmodel.cn/api/paas/v4/chat/completions',
    'openrouter': 'https://openrouter.ai/api/v1/chat/completions',
}
MODEL_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/-]{1,159}$')
_MAX_CREDENTIAL_BYTES = 65536


class NoProviderRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _credential_path(root: Path, provider: str, suffix: str) -> Path:
    if provider not in OFFICIAL_ENDPOINTS:
        raise ValueError('provider_not_supported')
    root = Path(root).resolve()
    path = root / 'config' / 'secrets' / (provider + suffix)
    if path.is_symlink() or path.parent.is_symlink() or path.resolve() != path:
        raise ValueError('provider_secret_path_not_allowed')
    return path


def _read_credential(path: Path) -> str:
    with path.open('rb') as stream:
        raw = stream.read(_MAX_CREDENTIAL_BYTES + 1)
    if len(raw) > _MAX_CREDENTIAL_BYTES:
        raise ValueError('provider_settings_unreadable')
    return raw.decode('utf-8-sig').strip()


def load_provider_settings(root: Path, provider: str):
    if provider not in OFFICIAL_ENDPOINTS:
        return None
    try:
        value = json.loads(_read_credential(_credential_path(root, provider, '_settings.json')))
    except FileNotFoundError:
        return None
    if (not isinstance(value, dict) or set(value) != {'model', 'ciphertext'}
            or not isinstance(value['model'], str) or not MODEL_ID.fullmatch(value['model'])
            or not isinstance(value['ciphertext'], str)):
        raise ValueError('provider_settings_unreadable')
    return value


def load_saved_provider_key(root: Path, provider: str, endpoint: str, expected_model=None) -> str:
    if os.name != 'nt' or OFFICIAL_ENDPOINTS.get(provider) != endpoint:
        return ''
    try:
        record = load_provider_settings(root, provider)
        if record is not None:
            if expected_model is not None and record['model'] != expected_model:
                return ''
            encoded = record['ciphertext']
        else:
            encoded = _read_credential(_credential_path(root, provider, '_api_key.dpapi'))
        if not encoded:
            return ''
        ciphertext = bytes.fromhex(encoded)
        return _dpapi_unprotect(ciphertext, b'').decode('utf-16-le').strip()
    except (OSError, ValueError, UnicodeError):
        return ''


def saved_provider_key_exists(root: Path, provider: str) -> bool:
    if provider not in OFFICIAL_ENDPOINTS:
        return False
    try:
        record = load_provider_settings(root, provider)
        if record is not None:
            return bool(record['ciphertext'])
        path = _credential_path(root, provider, '_api_key.dpapi')
        return path.is_file() and 0 < path.stat().st_size <= _MAX_CREDENTIAL_BYTES
    except (OSError, ValueError):
        return False


def save_provider_settings(root: Path, provider: str, api_key: str, model: str) -> None:
    if os.name != 'nt' or provider not in OFFICIAL_ENDPOINTS:
        raise ValueError('provider_secret_not_supported')
    import msvcrt

    key = str(api_key or '').strip()
    if key and (not 8 <= len(key) <= 2048 or any(char in key for char in ('\x00', '\r', '\n'))):
        raise ValueError('provider_secret_invalid')
    if not MODEL_ID.fullmatch(model):
        raise ValueError('provider_model_invalid')
    path = _credential_path(root, provider, '_settings.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _credential_path(root, provider, '_settings.lock')
    with lock_path.open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        if key:
            encrypted = _dpapi_protect(key.encode('utf-16-le'), b'').hex()
        else:
            previous = load_provider_settings(root, provider)
            if previous is not None:
                encrypted = previous['ciphertext']
            else:
                try:
                    encrypted = _read_credential(_credential_path(root, provider, '_api_key.dpapi'))
                except FileNotFoundError:
                    encrypted = ''
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', dir=str(path.parent),
                                             prefix=provider + '-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({'model': model, 'ciphertext': encrypted}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(str(temporary), str(path))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
