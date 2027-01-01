import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_reproducible_allowlisted_wheel(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            env = dict(os.environ, PAOS_OUTPUT=str(out), PYTHONDONTWRITEBYTECODE='1')
            command = [sys.executable, str(ROOT / 'scripts/build.py')]
            subprocess.run(command, env=env, check=True, capture_output=True)
            wheel = next(out.glob('*.whl'))
            first = hashlib.sha256(wheel.read_bytes()).digest()
            archive = hashlib.sha256((out / 'candidate.tar.gz').read_bytes()).digest()
            subprocess.run(command, env=env, check=True, capture_output=True)
            self.assertEqual(first, hashlib.sha256(wheel.read_bytes()).digest())
            self.assertEqual(archive, hashlib.sha256((out / 'candidate.tar.gz').read_bytes()).digest())
            with zipfile.ZipFile(wheel) as z:
                self.assertIn('agentos/cli.py', z.namelist())
                self.assertIn('agentos/authority.py', z.namelist())
                self.assertIn('agentos/service.py', z.namelist())
                self.assertIn('agentos/localteam.py', z.namelist())
                self.assertNotIn('README.md', z.namelist())
                self.assertIn(b'agentos = agentos.cli:main', z.read('agentos_local-0.3.0.dev1.dist-info/entry_points.txt'))

    def test_standard_sdist_allowlist_and_fixed_modes(self):
        import importlib.util
        import tarfile
        spec = importlib.util.spec_from_file_location('agentos_build', ROOT/'scripts/build.py')
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/build.build_sdist(temp)
            digest = hashlib.sha256(path.read_bytes()).digest()
            build.build_sdist(temp)
            self.assertEqual(digest,hashlib.sha256(path.read_bytes()).digest())
            with tarfile.open(path,'r:gz') as archive:
                files={x.name.removeprefix('agentos_local-0.3.0.dev1/'):x for x in archive.getmembers()}
                self.assertEqual(set(files),set(build.allowed)|{'PKG-INFO'})
                self.assertEqual(len(build.allowed),53)
                self.assertEqual(files['examples/codex-live-demo.py'].mode,0o755)
                self.assertTrue(all(x.mode==0o644 for key,x in files.items() if key not in build.EXECUTABLES))
                self.assertTrue(all(x.isfile() and x.uid==x.gid==x.mtime==0 for x in files.values()))
