import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import build_release


class ReleaseVersions(unittest.TestCase):
    def test_development_versions_are_local_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = json.loads((build_release.PLUGIN / "plugin.json").read_bytes())
            with patch.object(build_release, "ROOT", root), patch.object(build_release, "PLUGIN", root / "label_printer"):
                build_release.PLUGIN.mkdir()
                for version in ("1.1.1-dev1", "1.1.1-dev2", "1.1.1-dev0", "1.1.1-dev01", "1.1.1"):
                    (root / "pyproject.toml").write_text(f'[project]\nversion = "{version}"')
                    (build_release.PLUGIN / "plugin.json").write_text(json.dumps(dict(manifest, version=version)))
                    if "-dev0" in version:
                        with self.assertRaises(SystemExit):
                            build_release.validate(None)
                        continue
                    self.assertEqual(build_release.validate(None), version)
                    tag = f"label-printer-v{version}"
                    if "-dev" in version:
                        with self.assertRaises(SystemExit):
                            build_release.validate(tag)
                    else:
                        self.assertEqual(build_release.validate(tag), version)
