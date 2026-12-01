import json
import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path
from src_auto.provider_credentials import load_saved_provider_key, OFFICIAL_ENDPOINTS
from src_auto.provider_settings import ProviderSettingsStore

from tests.test_openrouter_secret import PROJECT_ROOT, _ps_quote, _run_powershell


class ProviderSettingsTests(unittest.TestCase):
    def test_corrupted_provider_remains_selectable_for_explicit_key_replacement(self):
        parent = PROJECT_ROOT / 'validation'
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(parent)) as temporary:
            root = Path(temporary)
            config = root / 'config'
            secrets = config / 'secrets'
            secrets.mkdir(parents=True)
            (config / 'models.yaml').write_text(json.dumps({'remote_providers': {
                name: {'endpoint': endpoint} for name, endpoint in OFFICIAL_ENDPOINTS.items()
            }}), encoding='utf-8')
            broken = secrets / 'deepseek_settings.json'
            broken.write_text('corrupted-private-fixture', encoding='utf-8')
            store = ProviderSettingsStore(root)
            providers = {item['id']: item for item in store.public_status()['providers']}
            self.assertTrue(providers['deepseek']['settingsUnreadable'])
            self.assertFalse(providers['deepseek']['keySaved'])
            self.assertFalse(providers['zhipu'].get('settingsUnreadable', False))
            self.assertNotIn('corrupted-private-fixture', json.dumps(providers))
            with self.assertRaises(ValueError):
                store.save('deepseek', '', 'fixture-model')
            self.assertEqual(broken.read_text(encoding='utf-8'), 'corrupted-private-fixture')
            self.assertTrue(store.save('deepseek', 'synthetic-replacement-key', 'fixture-model')['keySaved'])
            updated = store.public_status()['providers'][0]
            self.assertEqual(updated['model'], 'fixture-model')
            self.assertFalse(updated.get('settingsUnreadable', False))

    def test_failed_atomic_save_preserves_previous_key_and_model(self):
        parent = PROJECT_ROOT / 'validation'
        with tempfile.TemporaryDirectory(dir=str(parent)) as temporary:
            root = Path(temporary)
            (root / 'config').mkdir()
            (root / 'config' / 'models.yaml').write_text(json.dumps({'remote_providers': {
                'deepseek': {'model': 'fixture-old', 'endpoint': OFFICIAL_ENDPOINTS['deepseek']},
            }}), encoding='utf-8')
            store = ProviderSettingsStore(root)
            store.save('deepseek', 'synthetic-old-key', 'fixture-old')
            from src_auto import provider_credentials
            replace = provider_credentials.os.replace

            def fail_on_settings(source, destination):
                if str(destination).endswith(('_settings.json', 'models.yaml')):
                    raise PermissionError('fixture file is locked')
                return replace(source, destination)

            with patch.object(provider_credentials.os, 'replace', side_effect=fail_on_settings):
                with self.assertRaises(PermissionError):
                    store.save('deepseek', 'synthetic-new-key', 'fixture-new')
            self.assertEqual(store._provider('deepseek')['model'], 'fixture-old')
            self.assertEqual(load_saved_provider_key(root, 'deepseek', OFFICIAL_ENDPOINTS['deepseek']), 'synthetic-old-key')

    def test_settings_probe_caps_response_without_echoing_body(self):
        import io
        from unittest.mock import patch
        opener = lambda request, timeout: io.BytesIO(b'x' * (256 * 1024 + 1))
        with patch('src_auto.provider_settings.load_saved_provider_key', return_value='test-placeholder'):
            result = ProviderSettingsStore(PROJECT_ROOT, opener=opener).test_connection('deepseek')
        self.assertEqual(result, {'ok': False, 'code': 'provider_response_too_large'})

    def test_settings_probe_enforces_caller_budget_without_retry(self):
        import threading
        from unittest.mock import patch
        calls = []
        finish = threading.Event()
        def opener(request, timeout):
            calls.append(timeout)
            finish.wait(2)
            raise TimeoutError()
        store = ProviderSettingsStore(PROJECT_ROOT, opener=opener)
        try:
            with patch('src_auto.provider_settings.load_saved_provider_key', return_value='test-placeholder'):
                with patch('src_auto.provider_settings.PROVIDER_TEST_TIMEOUT', 0.05):
                    self.assertEqual(store.test_connection('deepseek')['code'], 'provider_timeout')
                    self.assertEqual(store.test_connection('deepseek')['code'], 'provider_test_busy')
                    self.assertEqual(len(calls), 1)
        finally:
            finish.set()

    def test_inline_settings_never_returns_secret_and_saves_official_provider(self):
        parent = PROJECT_ROOT / 'validation'
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(parent)) as temporary:
            root = Path(temporary)
            config = root / 'config'
            config.mkdir()
            (config / 'models.yaml').write_text(json.dumps({'remote_providers': {
                'deepseek': {'display_name': 'DeepSeek V4.1 Flash', 'model': 'deepseek-flash',
                             'endpoint': OFFICIAL_ENDPOINTS['deepseek']},
                'zhipu': {'display_name': 'GLM-5.3-Flash', 'model': 'glm-5.3-flash',
                          'endpoint': OFFICIAL_ENDPOINTS['zhipu']},
                'openrouter': {'display_name': 'OpenRouter', 'model': 'openrouter/free',
                               'endpoint': OFFICIAL_ENDPOINTS['openrouter']},
            }}), encoding='utf-8')
            store = ProviderSettingsStore(root)
            before = store.public_status()
            self.assertFalse(before['providers'][0]['keySaved'])
            self.assertNotIn('apiKey', json.dumps(before))
            saved = store.save('deepseek', 'synthetic-browser-key', 'deepseek-flash')
            self.assertTrue(saved['keySaved'])
            self.assertNotIn('synthetic-browser-key', json.dumps(saved))
            self.assertEqual(load_saved_provider_key(root, 'deepseek', OFFICIAL_ENDPOINTS['deepseek']), 'synthetic-browser-key')

    def test_inline_settings_rejects_arbitrary_provider_model_and_endpoint(self):
        with self.assertRaises(ValueError):
            ProviderSettingsStore(PROJECT_ROOT).save('not-a-provider', 'secret', 'model')
        with self.assertRaises(ValueError):
            ProviderSettingsStore(PROJECT_ROOT).save('deepseek', 'secret', '../bad model')

    def test_saved_powershell_key_can_be_read_by_python_but_not_sent_to_custom_host(self):
        parent = PROJECT_ROOT / 'validation'
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(parent)) as temporary:
            root = Path(temporary)
            self.run_ps("$secure=ConvertTo-SecureString 'synthetic-integration-key' -AsPlainText -Force; "
                        "[void](Protect-SrcAutoProviderKey -Provider zhipu -SecureKey $secure -ProjectRoot " + _ps_quote(root) + ")")
            self.assertEqual(load_saved_provider_key(root, 'zhipu', OFFICIAL_ENDPOINTS['zhipu']), 'synthetic-integration-key')
            self.assertEqual(load_saved_provider_key(root, 'zhipu', 'https://example.com/chat'), '')

    def run_ps(self, command):
        secret = PROJECT_ROOT / 'tools' / 'provider_secret.ps1'
        settings = PROJECT_ROOT / 'tools' / 'ai_provider_settings.ps1'
        result = _run_powershell(
            "$ErrorActionPreference='Stop'; . " + _ps_quote(secret) + '; . ' + _ps_quote(settings) + '; ' + command
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_provider_secret_round_trip_and_exact_project_path(self):
        result = self.run_ps(r'''
        $root = Join-Path $PWD ('validation/provider-secret-' + [guid]::NewGuid().ToString('N'))
        try {
          $secure = ConvertTo-SecureString 'unit-test-only-key' -AsPlainText -Force
          $path = Protect-SrcAutoProviderKey -Provider zhipu -SecureKey $secure -ProjectRoot $root
          $plain = Unprotect-SrcAutoProviderKey -Provider zhipu -ProjectRoot $root
          if($plain -ne 'unit-test-only-key'){throw 'round_trip_failed'}
          [pscustomobject]@{path=$path;saved=(Test-SrcAutoProviderKeySaved -Provider zhipu -ProjectRoot $root)} | ConvertTo-Json -Compress
        } finally { if(Test-Path -LiteralPath $root){Remove-Item -LiteralPath $root -Recurse -Force} }
        ''')
        value = json.loads(result)
        self.assertTrue(value['saved'])
        self.assertTrue(value['path'].endswith(r'config\secrets\zhipu_api_key.dpapi'))

    def test_model_save_preserves_other_providers_and_rejects_invalid_id(self):
        result = self.run_ps(r'''
        $root = Join-Path $PWD ('validation/provider-config-' + [guid]::NewGuid().ToString('N'))
        $null = New-Item -ItemType Directory -Path (Join-Path $root 'config') -Force
        $initial = '{"remote_providers":{"deepseek":{"model":"keep"},"zhipu":{"model":"glm-4.7-flash"},"openrouter":{"model":"keep-or"}}}'
        [IO.File]::WriteAllText((Join-Path $root 'config/models.yaml'), $initial)
        try {
          Save-SrcAutoProviderModel -Provider zhipu -ModelId 'glm-5.2' -ProjectRoot $root
          $saved = Get-Content -Raw (Join-Path $root 'config/models.yaml') | ConvertFrom-Json
          if($saved.remote_providers.deepseek.model -ne 'keep' -or $saved.remote_providers.openrouter.model -ne 'keep-or'){throw 'other_provider_changed'}
          try { Save-SrcAutoProviderModel -Provider zhipu -ModelId '../bad model' -ProjectRoot $root; throw 'invalid_model_accepted' }
          catch { if($_.Exception.Message -ne 'provider_model_invalid'){throw} }
          $saved.remote_providers.zhipu.model
        } finally { [IO.Directory]::Delete($root, $true) }
        ''')
        self.assertEqual(result, 'glm-5.2')

    def test_catalog_lookup_requires_explicit_network_permission(self):
        result = self.run_ps(r'''
        try { Get-SrcAutoProviderModels -Provider deepseek -ProjectRoot $PWD; throw 'network_allowed' }
        catch { if($_.Exception.Message -ne 'network_check_not_enabled'){throw}; 'blocked' }
        ''')
        self.assertEqual(result, 'blocked')

    def test_connection_requires_permission_and_returns_safe_missing_key_error(self):
        result = self.run_ps(r'''
        try { Test-SrcAutoProviderConnection -Provider zhipu -ProjectRoot $PWD; throw 'network_allowed' }
        catch { if($_.Exception.Message -ne 'network_check_not_enabled'){throw} }
        function Unprotect-SrcAutoProviderKey { throw 'secret-body-never-display' }
        Test-SrcAutoProviderConnection -Provider zhipu -ProjectRoot $PWD -AllowNetwork
        ''')
        self.assertEqual(result, 'request_failed')

    def test_zhipu_probe_uses_saved_key_and_fixed_minimal_message(self):
        result = self.run_ps(r'''
        $root = Join-Path $PWD ('validation/provider-probe-' + [guid]::NewGuid().ToString('N'))
        $null = New-Item -ItemType Directory -Path (Join-Path $root 'config') -Force
        [IO.File]::WriteAllText((Join-Path $root 'config/models.yaml'), '{"remote_providers":{"zhipu":{"model":"glm-4.7-flash","endpoint":"https://open.bigmodel.cn/api/paas/v4/chat/completions"}}}')
        try {
          $secure = ConvertTo-SecureString 'dummy-zhipu-key' -AsPlainText -Force
          [void](Protect-SrcAutoProviderKey -Provider zhipu -SecureKey $secure -ProjectRoot $root)
          function Invoke-RestMethod {
            param($Method,$Uri,$Headers,$ContentType,$Body,$TimeoutSec,$MaximumRedirection)
            $payload = $Body | ConvertFrom-Json
            if($Headers.Authorization -ne 'Bearer dummy-zhipu-key'){throw 'missing_key'}
            if($payload.model -ne 'glm-4.7-flash' -or $payload.messages[0].content -ne 'Reply with OK only.'){throw 'incorrect_payload'}
            return @{choices=@(@{message=@{content='OK'}})}
          }
          Test-SrcAutoProviderConnection -Provider zhipu -ProjectRoot $root -AllowNetwork
        } finally { if(Test-Path -LiteralPath $root){Remove-Item -LiteralPath $root -Recurse -Force} }
        ''')
        self.assertEqual(result, 'reachable_model_available')


if __name__ == '__main__':
    unittest.main()
