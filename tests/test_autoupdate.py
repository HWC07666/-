"""Tests for 摸鱼台球 dual-source (LAN + online) self-updater and in-place overwrite script."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dib import config
from dib.autoupdate import (
    LanUpdateServer,
    _clean_pyinstaller_env,
    build_replace_script,
    check_for_update,
    download_update_exe,
    expand_download_urls,
    expand_feed_urls,
    file_sha256,
    parse_github_release_api,
)


class AutoUpdateTests(unittest.TestCase):
    def test_product_name_is_moyu_billiards(self):
        self.assertEqual(config.PRODUCT_NAME, '摸鱼台球')
        self.assertEqual(config.AUTHOR, '摸鱼大王')
        self.assertEqual(config.CREDIT, '作者: 摸鱼大王')

    def test_lan_update_server_discovery_download_and_sha256_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fake_exe = tmp_dir / '摸鱼台球.exe'
            fake_exe.write_bytes(b'MZ' + b'\x90' * 128 * 1024)
            expected_sha = file_sha256(fake_exe)

            server = LanUpdateServer(
                fake_exe,
                version='9.9.9',
                notes='测试新版更新说明',
                http_port=0,
                discovery_port=24991,
            )
            self.assertTrue(server.start())
            try:
                # 1. Check via online/HTTP URL (same path as direct peer HTTP)
                info = check_for_update(
                    '0.5.0',
                    online_url=f'http://127.0.0.1:{server.http_port}/update.json',
                    lan_timeout=0.2,
                    discovery_port=24992,
                )
                self.assertIsNotNone(info)
                self.assertEqual(info['version'], '9.9.9')
                self.assertEqual(info['sha256'], expected_sha)

                # 2. Check via known_peers direct HTTP fallback
                peer_info = check_for_update(
                    '0.5.0',
                    online_url='',
                    lan_timeout=0.1,
                    discovery_port=24992,
                    known_peers=['127.0.0.1'],
                    http_port=server.http_port,
                )
                self.assertIsNotNone(peer_info)
                self.assertEqual(peer_info['version'], '9.9.9')

                # 3. Same or older version must return None
                same = check_for_update(
                    '9.9.9',
                    online_url=f'http://127.0.0.1:{server.http_port}/update.json',
                    lan_timeout=0.1,
                    discovery_port=24992,
                )
                self.assertIsNone(same)

                # 4. Download & verify valid PE + SHA-256
                downloaded = tmp_dir / 'downloaded.exe'
                progress_calls = []
                # Point download URL to 127.0.0.1 so test works even in offline/loopback environments.
                local_info = dict(info, download_url=f'http://127.0.0.1:{server.http_port}/app.exe')
                download_update_exe(local_info, downloaded, on_progress=lambda d, t: progress_calls.append((d, t)))
                self.assertTrue(downloaded.is_file())
                self.assertEqual(file_sha256(downloaded), expected_sha)
                self.assertGreater(len(progress_calls), 0)

                # 5. Tampered SHA-256 must fail and clean up temp file
                bad_info = dict(local_info, sha256='0' * 64)
                bad_dest = tmp_dir / 'bad.exe'
                with self.assertRaises(ValueError):
                    download_update_exe(bad_info, bad_dest)
                self.assertFalse(bad_dest.exists())
            finally:
                server.close()

    def test_replace_script_preserves_chinese_exe_path(self):
        script = build_replace_script(
            Path(r'C:\Temp\moyu-update-0.8.2.exe'),
            Path(r'D:\Downloads\摸鱼台球.exe'),
            12345,
            parent_pid=12340,
        )
        self.assertIn('摸鱼台球.exe', script)
        self.assertIn('$oldPid = 12345', script)
        self.assertIn('$parentPid = 12340', script)
        self.assertIn('_PYI_*', script)
        self.assertIn('PYINSTALLER_RESET_ENVIRONMENT', script)
        self.assertIn('Copy-Item -LiteralPath $src -Destination $dst -Force', script)
        self.assertIn('Start-Process -FilePath $dst -WorkingDirectory $workDir', script)

        import os
        os.environ['_PYI_APPLICATION_HOME_DIR'] = r'C:\Fake\_MEI1234'
        os.environ['_MEIPASS2'] = r'C:\Fake\_MEI1234'
        try:
            cleaned = _clean_pyinstaller_env()
            self.assertNotIn('_PYI_APPLICATION_HOME_DIR', cleaned)
            self.assertNotIn('_MEIPASS2', cleaned)
            self.assertEqual(cleaned.get('PYINSTALLER_RESET_ENVIRONMENT'), '1')
        finally:
            os.environ.pop('_PYI_APPLICATION_HOME_DIR', None)
            os.environ.pop('_MEIPASS2', None)

    def test_three_tier_github_cdn_mirror_expansion_and_api_parse(self):
        self.assertEqual(config.GITHUB_OWNER, 'HWC07666')
        self.assertEqual(config.GITHUB_REPO, '-')
        feeds = expand_feed_urls(config.DEFAULT_UPDATE_URL)
        urls = [u for u, _, _ in feeds]
        self.assertTrue(any('cdn.jsdelivr.net/gh/HWC07666/-@main/update.json' in u for u in urls))
        self.assertTrue(any('ghfast.top' in u for u in urls))
        self.assertTrue(any('api.github.com/repos/HWC07666/-/releases/latest' in u for u in urls))

        dl = expand_download_urls('https://github.com/HWC07666/-/releases/download/v0.7.1/MoyuBilliards.exe')
        self.assertGreaterEqual(len(dl), 3)
        self.assertTrue(any(u.startswith('https://ghfast.top/') for u in dl))

        fake_api = (
            b'{"tag_name":"v9.9.9","body":"new stuff","published_at":"2026-12-08T00:00:00Z",'
            b'"assets":[{"name":"MoyuBilliards.exe","size":123456,'
            b'"browser_download_url":"https://github.com/HWC07666/-/releases/download/v9.9.9/MoyuBilliards.exe"}]}'
        )
        parsed = parse_github_release_api(fake_api, '0.7.0')
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['version'], '9.9.9')
        self.assertTrue(parsed['download_url'].endswith('/MoyuBilliards.exe'))


if __name__ == '__main__':
    unittest.main()
