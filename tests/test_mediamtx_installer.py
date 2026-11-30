import io
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from constants import MEDIAMTX_BINARY
from sound_outputs.mediamtx_installer import MediaMTXInstaller, platform_asset_suffix


class TestPlatformAssetSuffix(unittest.TestCase):
    def test_macos_arm(self):
        self.assertEqual(platform_asset_suffix('darwin', 'arm64'), '_darwin_arm64.tar.gz')

    def test_macos_intel(self):
        self.assertEqual(platform_asset_suffix('darwin', 'x86_64'), '_darwin_amd64.tar.gz')

    def test_windows(self):
        self.assertEqual(platform_asset_suffix('win32', 'AMD64'), '_windows_amd64.zip')

    def test_linux_arm(self):
        self.assertEqual(platform_asset_suffix('linux', 'aarch64'), '_linux_arm64.tar.gz')

    def test_unsupported(self):
        self.assertIsNone(platform_asset_suffix('darwin', 'ppc'))
        self.assertIsNone(platform_asset_suffix('sunos5', 'x86_64'))

    def test_asset_matches(self):
        self.assertTrue(MediaMTXInstaller.matches_suffix('mediamtx_v1.9.0_darwin_arm64.tar.gz', '_darwin_arm64.tar.gz'))
        self.assertFalse(MediaMTXInstaller.matches_suffix('checksums.sha256', '_darwin_arm64.tar.gz'))


class TestExtractBinary(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.install_dir = self.tmp / 'install'
        self.install_dir.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_extract_from_tar_gz(self):
        archive = self.tmp / 'mediamtx.tar.gz'
        with tarfile.open(archive, 'w:gz') as tf:
            for name, content in ((MEDIAMTX_BINARY, b'binary'), ('mediamtx.yml', b'cfg'), ('LICENSE', b'MIT')):
                info = tarfile.TarInfo(name)
                info.size = len(content)
                tf.addfile(info, io.BytesIO(content))

        target = MediaMTXInstaller.extract_binary(archive, self.install_dir)

        self.assertEqual(target.read_bytes(), b'binary')
        self.assertTrue((self.install_dir / 'LICENSE').exists())
        self.assertFalse((self.install_dir / 'mediamtx.yml').exists())

    def test_extract_from_zip(self):
        archive = self.tmp / 'mediamtx.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr(MEDIAMTX_BINARY, b'binary')
        target = MediaMTXInstaller.extract_binary(archive, self.install_dir)
        self.assertEqual(target.read_bytes(), b'binary')

    def test_missing_binary_raises(self):
        archive = self.tmp / 'empty.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('README.md', b'nothing')
        with self.assertRaises(RuntimeError):
            MediaMTXInstaller.extract_binary(archive, self.install_dir)


class TestInstallerRun(unittest.TestCase):
    @patch('sound_outputs.mediamtx_installer.platform_asset_suffix', return_value=None)
    def test_unsupported_platform_emits_failure(self, _suffix):
        with tempfile.TemporaryDirectory() as tmp:
            installer = MediaMTXInstaller(Path(tmp))
            results = []
            installer.finished.connect(lambda ok, msg: results.append((ok, msg)))
            installer.run()
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0][0])
        self.assertIn('Unsupported platform', results[0][1])


if __name__ == '__main__':
    unittest.main()
