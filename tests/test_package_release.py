"""Validate executable release metadata and player docs in the texture ZIP."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = runpy.run_path(str(ROOT / 'tools/package_release.py'))


class PackageReleaseTests(unittest.TestCase):
    def test_toc_requires_unique_exact_metadata(self):
        read_version = PACKAGE['toc_version']
        self.assertEqual(read_version('## Interface: 16001\n## Version: 1.2\n'), '1.2')
        for toc in (
            '## Interface: 160010\n## Version: 1.2\n',
            '## Interface: 16001\n## Interface: 16001\n## Version: 1.2\n',
            '## Interface: 16001\n## Version: 1.2\n## Version: 1.3\n',
        ):
            with self.subTest(toc=toc), self.assertRaises(ValueError):
                read_version(toc)

    def test_package_includes_canonical_readme_without_an_installed_copy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pack = root/'pack'
            pack.mkdir()
            (pack/'DandyMapData.toc').write_bytes((ROOT/'DandyMapData.toc').read_bytes())
            (pack/'Data.lua').write_text('DANDEMapData={version=1,maps={},tiles={}}', encoding='utf-8')
            (pack/'WMOExports.lua').write_text('-- Empty interior fixture', encoding='utf-8')
            (pack/'WMORecords.json').write_text('{}', encoding='utf-8')
            image = bytearray(21)
            image[2] = 2
            struct.pack_into('<HHB', image, 12, 1, 1, 24)
            (pack/'Ocean.tga').write_bytes(image)
            destination = root/'release'
            args = ['package_release.py', '--pack', str(pack), '--output', str(destination)]
            with patch.object(sys, 'argv', args), redirect_stdout(StringIO()):
                PACKAGE['main']()
            archive, = destination.glob('DandyMapData-*.zip')
            with ZipFile(archive) as release:
                self.assertIsNone(release.testzip())
                self.assertEqual(release.read('DandyMapData/README.md'), (ROOT/'README.md').read_bytes())
            self.assertFalse((pack/'README.md').exists())


if __name__ == '__main__':
    unittest.main()
