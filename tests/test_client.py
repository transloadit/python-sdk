import unittest
from unittest import mock
import json
import os
import platform
import subprocess
import time
import urllib.parse

import requests_mock

from . import request_body_matcher
from transloadit.async_client import AsyncTransloadit
from transloadit.client import Transloadit
from transloadit.response import Response


def get_expected_url(params):
    """Get expected URL from Node.js reference implementation."""
    if os.getenv('TEST_NODE_PARITY') != '1':
        return None

    # Skip Node.js parity testing on Windows
    if platform.system() == 'Windows':
        print('Skipping Node.js parity testing on Windows')
        return None

    # Check for npx before trying to use the CLI
    npx_path = subprocess.run(['which', 'npx'], capture_output=True)
    if npx_path.returncode != 0:
        raise RuntimeError('npx command not found. Please install Node.js (>=20) to use the Transloadit CLI.')

    cli_params = {k: v for k, v in params.items() if k not in {'auth_key', 'auth_secret'}}
    json_input = json.dumps(cli_params)
    env = os.environ.copy()
    env.update({
        'TRANSLOADIT_KEY': params.get('auth_key', ''),
        'TRANSLOADIT_SECRET': params.get('auth_secret', '')
    })

    result = subprocess.run(
        ['npx', '--yes', 'transloadit', 'smart_sig'],
        input=json_input,
        capture_output=True,
        text=True,
        env=env
    )

    if result.returncode != 0:
        raise RuntimeError(f'Transloadit CLI smart_sig failed: {result.stderr}')

    return result.stdout.strip()


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.transloadit = Transloadit("key", "secret")
        # Use fixed timestamp for all Smart CDN tests
        self.expire_at_ms = 1732550672867

    def assert_parity_with_node(self, url, params, message=''):
        """Assert that our URL matches the Node.js reference implementation."""
        expected_url = get_expected_url(params)
        if expected_url is not None:
            self.assertEqual(expected_url, url, message or 'URL should match Node.js reference implementation')

    def test_rejects_invalid_service_url(self):
        for service in ("", "   ", "https://", "ftp://api2.transloadit.com"):
            with self.assertRaises(ValueError):
                Transloadit("key", "secret", service=service)

    @requests_mock.Mocker()
    def test_get_assembly(self, mock):
        id_ = "abcdef12345"
        url = f"{self.transloadit.service}/assemblies/{id_}"
        mock.get(url, text='{"ok": "ASSEMBLY_COMPLETED", "assembly_id": "abcdef12345"}')

        response = self.transloadit.get_assembly(assembly_id=id_)
        self.assertEqual(response.data["ok"], "ASSEMBLY_COMPLETED")
        self.assertEqual(response.data["assembly_id"], "abcdef12345")

    def test_assembly_urls_are_trusted_and_unauthenticated(self):
        with mock.patch.object(self.transloadit.request, "public") as request_mock:
            for method in (self.transloadit.get_assembly, self.transloadit.cancel_assembly):
                with self.assertRaisesRegex(ValueError, "untrusted Assembly URL"):
                    method(assembly_url="https://example.com/assemblies/abc123")
            request_mock.assert_not_called()
            self.transloadit.get_assembly(
                assembly_url="https://api2-region.transloadit.com/assemblies/abc123",
            )
        request_mock.assert_called_once_with(
            "GET", "https://api2-region.transloadit.com/assemblies/abc123", params=None
        )


    def test_quotes_path_ids(self):
        with mock.patch.object(self.transloadit, '_request_assembly_url') as assembly_mock:
            with mock.patch.object(self.transloadit.request, 'get') as get_mock:
                self.transloadit.get_assembly(assembly_id='assembly/with?chars')
                self.transloadit.get_template('template/with?chars')

        self.assertEqual(
            get_mock.call_args_list,
            [mock.call('/templates/template%2Fwith%3Fchars')],
        )
        self.assertEqual(
            assembly_mock.call_args_list,
            [mock.call('/assemblies/assembly%2Fwith%3Fchars', 'GET')],
        )

    def test_rejects_invalid_template_ids(self):
        invalid_ids = ("", None, ".", "..")
        with mock.patch.object(self.transloadit.request, "get"):
            for template_id in invalid_ids:
                with self.assertRaises(ValueError):
                    self.transloadit.get_template(template_id)

        with mock.patch.object(self.transloadit.request, "put"):
            for template_id in invalid_ids:
                with self.assertRaises(ValueError):
                    self.transloadit.update_template(template_id, {"name": "foo"})

        with mock.patch.object(self.transloadit.request, "delete"):
            for template_id in invalid_ids:
                with self.assertRaises(ValueError):
                    self.transloadit.delete_template(template_id)


    @requests_mock.Mocker()
    def test_list_assemblies(self, mock):
        url = f"{self.transloadit.service}/assemblies"
        mock.get(url, text='{"items":[],"count":0}')

        response = self.transloadit.list_assemblies()
        self.assertEqual(response.data["items"], [])
        self.assertEqual(response.data["count"], 0)

    @requests_mock.Mocker()
    def test_cancel_assembly(self, mock):
        id_ = "abcdef12345"
        url = f"{self.transloadit.service}/assemblies/{id_}"
        mock.delete(
            url, text='{"ok": "ASSEMBLY_CANCELED", "assembly_id": "abcdef12345"}'
        )

        response = self.transloadit.cancel_assembly(id_)
        self.assertEqual(response.data["ok"], "ASSEMBLY_CANCELED")
        self.assertEqual(response.data["assembly_id"], "abcdef12345")

    @requests_mock.Mocker()
    def test_get_template(self, mock):
        id_ = "abcdef12345"
        url = f"{self.transloadit.service}/templates/{id_}"
        mock.get(url, text='{"ok": "TEMPLATE_FOUND", "id": "abcdef12345"}')

        response = self.transloadit.get_template(id_)
        self.assertEqual(response.data["ok"], "TEMPLATE_FOUND")
        self.assertEqual(response.data["id"], "abcdef12345")

    @requests_mock.Mocker()
    def test_list_templates(self, mock):
        url = f"{self.transloadit.service}/templates"
        mock.get(url, text='{"items":[],"count":0}')

        response = self.transloadit.list_templates()
        self.assertEqual(response.data["items"], [])
        self.assertEqual(response.data["count"], 0)

    @requests_mock.Mocker()
    def test_update_template(self, mock):
        id_ = "abcdef12345"
        url = f"{self.transloadit.service}/templates/{id_}"
        sub_body = '"name": "foo_bar"'
        mock.put(
            url,
            text='{"ok": "TEMPLATE_UPDATED", "id": "abcdef12345"}',
            additional_matcher=request_body_matcher(urllib.parse.quote_plus(sub_body)),
        )

        response = self.transloadit.update_template(id_, {"name": "foo_bar"})
        self.assertEqual(response.data["ok"], "TEMPLATE_UPDATED")
        self.assertEqual(response.data["id"], "abcdef12345")

    @requests_mock.Mocker()
    def test_delete_tempalte(self, mock):
        id_ = "abcdef12345"
        url = f"{self.transloadit.service}/templates/{id_}"
        mock.delete(url, text='{"ok": "TEMPLATE_DELETED"}')

        response = self.transloadit.delete_template(id_)
        self.assertEqual(response.data["ok"], "TEMPLATE_DELETED")

    @requests_mock.Mocker()
    def test_get_bill(self, mock):
        year = 2017
        month = 9
        url = f"/bill/{year}-0{month}"
        mock.get(url, text='{"ok":"BILL_FOUND"}')

        response = self.transloadit.get_bill(month, year)
        self.assertEqual(response.data["ok"], "BILL_FOUND")

    def test_get_signed_smart_cdn_url(self):
        """Test Smart CDN URL signing with various scenarios."""
        client = Transloadit("test-key", "test-secret")

        # Test basic URL generation
        params = {
            'workspace': 'workspace',
            'template': 'template',
            'input': 'file.jpg',
            'auth_key': 'test-key',
            'auth_secret': 'test-secret',
            'expire_at_ms': self.expire_at_ms
        }

        with mock.patch('time.time', return_value=self.expire_at_ms/1000 - 3600):
            url = client.get_signed_smart_cdn_url(
                params['workspace'],
                params['template'],
                params['input'],
                {},
                expires_at_ms=self.expire_at_ms
            )

        expected_url = 'https://workspace.tlcdn.com/template/file.jpg?auth_key=test-key&exp=1732550672867&sig=sha256%3Ad994b8a737db1c43d6e04a07018dc33e8e28b23b27854bd6383d828a212cfffb'
        self.assertEqual(url, expected_url, 'Basic URL should match expected')
        self.assert_parity_with_node(url, params)

        # Test with different input field
        params['input'] = 'input.jpg'
        with mock.patch('time.time', return_value=self.expire_at_ms/1000 - 3600):
            url = client.get_signed_smart_cdn_url(
                params['workspace'],
                params['template'],
                params['input'],
                {},
                expires_at_ms=self.expire_at_ms
            )

        expected_url = 'https://workspace.tlcdn.com/template/input.jpg?auth_key=test-key&exp=1732550672867&sig=sha256%3A75991f02828d194792c9c99f8fea65761bcc4c62dbb287a84f642033128297c0'
        self.assertEqual(url, expected_url, 'URL with different input should match expected')
        self.assert_parity_with_node(url, params)

        # Test with additional parameters
        params['input'] = 'file.jpg'
        params['url_params'] = {'width': 100}
        with mock.patch('time.time', return_value=self.expire_at_ms/1000 - 3600):
            url = client.get_signed_smart_cdn_url(
                params['workspace'],
                params['template'],
                params['input'],
                params['url_params'],
                expires_at_ms=self.expire_at_ms
            )

        expected_url = 'https://workspace.tlcdn.com/template/file.jpg?auth_key=test-key&exp=1732550672867&width=100&sig=sha256%3Ae5271d8fb6482d9351ebe4285b6fc75539c4d311ff125c4d76d690ad71c258ef'
        self.assertEqual(url, expected_url, 'URL with additional params should match expected')
        self.assert_parity_with_node(url, params)

        # Test with empty parameter string
        params['url_params'] = {'width': '', 'height': '200'}
        with mock.patch('time.time', return_value=self.expire_at_ms/1000 - 3600):
            url = client.get_signed_smart_cdn_url(
                params['workspace'],
                params['template'],
                params['input'],
                params['url_params'],
                expires_at_ms=self.expire_at_ms
            )

        expected_url = 'https://workspace.tlcdn.com/template/file.jpg?auth_key=test-key&exp=1732550672867&height=200&width=&sig=sha256%3A1a26733c859f070bc3d83eb3174650d7a0155642e44a5ac448a43bc728bc0f85'
        self.assertEqual(url, expected_url, 'URL with empty param should match expected')
        self.assert_parity_with_node(url, params)

        # Test with null parameter (should be excluded)
        params['url_params'] = {'width': None, 'height': '200'}
        with mock.patch('time.time', return_value=self.expire_at_ms/1000 - 3600):
            url = client.get_signed_smart_cdn_url(
                params['workspace'],
                params['template'],
                params['input'],
                params['url_params'],
                expires_at_ms=self.expire_at_ms
            )

        expected_url = 'https://workspace.tlcdn.com/template/file.jpg?auth_key=test-key&exp=1732550672867&height=200&sig=sha256%3Adb740ebdfad6e766ebf6516ed5ff6543174709f8916a254f8d069c1701cef517'
        self.assertEqual(url, expected_url, 'URL with null param should match expected')
        self.assert_parity_with_node(url, params)

        # Test with only empty parameter
        params['url_params'] = {'width': ''}
        with mock.patch('time.time', return_value=self.expire_at_ms/1000 - 3600):
            url = client.get_signed_smart_cdn_url(
                params['workspace'],
                params['template'],
                params['input'],
                params['url_params'],
                expires_at_ms=self.expire_at_ms
            )

        expected_url = 'https://workspace.tlcdn.com/template/file.jpg?auth_key=test-key&exp=1732550672867&width=&sig=sha256%3A840426f9ac72dde02fd080f09b2304d659fdd41e630b1036927ec1336c312e9d'
        self.assertEqual(url, expected_url, 'URL with only empty param should match expected')
        self.assert_parity_with_node(url, params)

        # Test default expiry (should be about 1 hour from now)
        params['url_params'] = {}
        del params['expire_at_ms']
        now = time.time()
        url = client.get_signed_smart_cdn_url(
            params['workspace'],
            params['template'],
            params['input']
        )

        import re
        match = re.search(r'exp=(\d+)', url)
        self.assertIsNotNone(match, 'URL should contain expiry timestamp')

        expiry = int(match.group(1))
        now_ms = int(now * 1000)
        one_hour = 60 * 60 * 1000

        self.assertGreater(expiry, now_ms, 'Expiry should be in the future')
        self.assertLess(expiry, now_ms + one_hour + 5000, 'Expiry should be about 1 hour from now')
        self.assertGreater(expiry, now_ms + one_hour - 5000, 'Expiry should be about 1 hour from now')

        # For parity test, set the exact expiry time to match Node.js
        params['expire_at_ms'] = expiry
        self.assert_parity_with_node(url, params)

    def test_get_signed_smart_cdn_url_rejects_invalid_workspace_and_reserved_params(self):
        client = Transloadit("test-key", "test-secret")

        for workspace in ("", "-workspace", "workspace-", "Acme Workspace", "bad.workspace"):
            with self.assertRaises(ValueError):
                client.get_signed_smart_cdn_url(workspace, "template", "file.jpg")

        for reserved_key in ("auth_key", "exp", "sig"):
            with self.assertRaises(ValueError):
                client.get_signed_smart_cdn_url(
                    "workspace",
                    "template",
                    "file.jpg",
                    {reserved_key: "override"},
                )

    def test_get_signed_smart_cdn_url_encodes_like_node(self):
        # Expected values were created with getSignedSmartCdnUrl() of @transloadit/utils.
        cases = [
            ("template", "my file (1).jpg", {},
             "template/my%20file%20(1).jpg?auth_key=test-key&exp=1732550672867&sig=sha256%3Ab4cda422f504bf850da6db9548491416741c52597e540a52db55ff4e97e34d5b"),
            ("my template (v2)", "folder/a b.jpg", {},
             "my%20template%20(v2)/folder%2Fa%20b.jpg?auth_key=test-key&exp=1732550672867&sig=sha256%3A8a736b604b300b727a507033995e3f8e72070875f1d20b0478e00d2ffb6d4cdc"),
            ("template", "it's!*+~&=%?#/x.jpg", {},
             "template/it's!*%2B~%26%3D%25%3F%23%2Fx.jpg?auth_key=test-key&exp=1732550672867&sig=sha256%3Af067e959e9c14f6c2be9cdf8a0e7e67e2fff9265d23c4a632c9cbfa077c1fa9a"),
            ("template", "100%25/%20.jpg", {},
             "template/100%2525%2F%2520.jpg?auth_key=test-key&exp=1732550672867&sig=sha256%3A325c114b70dd45f2b08089b59e74e7ec66f18b46d7bd3047534f54ebfc83d71d"),
            ("template", "héllo/日本語 😀.jpg", {},
             "template/h%C3%A9llo%2F%E6%97%A5%E6%9C%AC%E8%AA%9E%20%F0%9F%98%80.jpg?auth_key=test-key&exp=1732550672867&sig=sha256%3A8d8712a9c4093209a0894eefbace6b666de6614ace8a67bbb954f0a7c27b453e"),
            ("template", "", {},
             "template/?auth_key=test-key&exp=1732550672867&sig=sha256%3Aca050c09787133db7d6172fe4f6c4e24800186fce727bbd36d332dabf951fa16"),
            ("template", "file.jpg", {"text": "a b(c)!'*+~&=%/?#"},
             "template/file.jpg?auth_key=test-key&exp=1732550672867&text=a+b%28c%29%21%27*%2B%7E%26%3D%25%2F%3F%23&sig=sha256%3A649e35ce6eeed78271d00b5105dd4b871dd7a3074fee7df4f8a6f1f6c86a7747"),
            ("template", "file.jpg", {"k *~(é)": "é日本😀"},
             "template/file.jpg?auth_key=test-key&exp=1732550672867&k+*%7E%28%C3%A9%29=%C3%A9%E6%97%A5%E6%9C%AC%F0%9F%98%80&sig=sha256%3A935f3eb9c7706fa8277e3fb5729ad82fb7324615d82f67006910e1ed1641fdd2"),
            # Repeated parameters keep their order.
            ("template", "file.jpg", {"empty": "", "none": [], "tags": ["b", "a", "", "a b"]},
             "template/file.jpg?auth_key=test-key&empty=&exp=1732550672867&tags=b&tags=a&tags=&tags=a+b&sig=sha256%3A3f1b03244602eed937fcc90e351a386c85b0b86f95bf12f48f6f3615f833335e"),
            ("template", "file.jpg",
             {"b": "1", "a": "2", "Z": "3", "a b": "4", "a*": "5", "a~": "6", "_": "7", "é": "8"},
             "template/file.jpg?Z=3&_=7&a=2&a+b=4&a*=5&auth_key=test-key&a%7E=6&b=1&exp=1732550672867&%C3%A9=8&sig=sha256%3A9e16b047fe06e03fb2494fa52ab77c0c943bc925c667077f3a49c22b9a1994b5"),
            ("template", "file.jpg", {"\uff5a": "1", "😀": "2", "z": "3"},
             "template/file.jpg?auth_key=test-key&exp=1732550672867&z=3&%F0%9F%98%80=2&%EF%BD%9A=1&sig=sha256%3A8c4b5991107af52e4c756341f4e3de3c991e9be90820903b4dd31972ef94eb88"),
            ("my-template_1.0", "file-1_a.jpg", {"width": 100, "crop": True},
             "my-template_1.0/file-1_a.jpg?auth_key=test-key&crop=true&exp=1732550672867&width=100&sig=sha256%3A8cc0291375b9a5bea37fb41a3be3a72ea68042a4a9c7b6e5835ed4fea0cfa1ce"),
        ]
        for client_class in (Transloadit, AsyncTransloadit):
            client = client_class("test-key", "test-secret")
            for template, input_, url_params, expected in cases:
                with self.subTest(client=client_class.__name__, input=input_, url_params=url_params):
                    url = client.get_signed_smart_cdn_url(
                        "workspace", template, input_, url_params, expires_at_ms=self.expire_at_ms
                    )
                    self.assertEqual(url, "https://workspace.tlcdn.com/" + expected)
