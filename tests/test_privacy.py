import os, pathlib, sqlite3, subprocess, sys, tempfile, unittest

class PrivacyTest(unittest.TestCase):
    def test_artifacts_and_negative_canary(self):
        root=pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')) as tmp:
            base=pathlib.Path(tmp); marker='PRIVATE_'+os.urandom(16).hex()
            config=base/'config'; data=base/'data'; output=base/'out'
            for p in (config,data,output): p.mkdir()
            (config/'settings').write_text(marker)
            (base/marker).write_text(marker)
            (base/'private.log').write_text(marker)
            db=sqlite3.connect(data/'private.sqlite'); db.execute('create table canary(v text)'); db.execute('insert into canary values (?)',(marker,)); db.commit(); db.close()
            env=dict(os.environ, HOME=str(base), XDG_CONFIG_HOME=str(config), XDG_DATA_HOME=str(data), PAOS_OUTPUT=str(output), PYTHONDONTWRITEBYTECODE='1')
            outputs=[]
            for args in (('-m','agentos','export'),('-m','agentos','diagnostics')):
                r=subprocess.run([sys.executable,*args],cwd=root,env=env,capture_output=True,text=True)
                self.assertEqual(r.returncode,0,r.stderr); outputs.append(r.stdout+r.stderr)
            log=output/'ci.txt'; log.write_text(''.join(outputs))
            scan=[sys.executable,'scripts/scan.py','--marker',marker]
            for path in (root, log):
                self.assertEqual(subprocess.run(scan+[str(path)],cwd=root,capture_output=True).returncode,0)
            self.assertNotEqual(subprocess.run(scan+[str(base/marker)],cwd=root,capture_output=True).returncode,0)

class ScannerRegressionTest(unittest.TestCase):
    def test_encoded_nested_and_archive_links(self):
        import io, tarfile, zipfile
        root=pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')) as tmp:
            base=pathlib.Path(tmp); marker='UNIQUE_SYNTHETIC_74291'; scan=[sys.executable,str(root/'scripts/scan.py'),'--marker',marker]
            encoded=base/'encoded'; encoded.write_bytes(marker.encode('utf-16le'))
            inner=io.BytesIO()
            with zipfile.ZipFile(inner,'w') as z: z.writestr('x',marker)
            outer=base/'nested.zip'
            with zipfile.ZipFile(outer,'w') as z: z.writestr('inner.zip',inner.getvalue())
            link=base/'link.tar'
            with tarfile.open(link,'w') as t:
                info=tarfile.TarInfo('link'); info.type=tarfile.SYMTYPE; info.linkname='elsewhere'; t.addfile(info)
            for path in (encoded,outer,link): self.assertNotEqual(subprocess.run(scan+[str(path)],capture_output=True).returncode,0)
            clean=base/'clean'; clean.write_text('safe'); self.assertEqual(subprocess.run(scan+[str(clean)],capture_output=True).returncode,0)

    def test_paths_and_hidden_directories(self):
        import io, tarfile, zipfile
        root=pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')) as tmp:
            base=pathlib.Path(tmp); marker='UNIQUE_SYNTHETIC_74291'; scan=[sys.executable,str(root/'scripts/scan.py'),'--marker',marker]
            for name in ('.git','__pycache__'):
                folder=base/name; (folder/'nested').mkdir(parents=True)
                f=folder/'nested'/'item'; f.write_text('safe')
                self.assertEqual(subprocess.run(scan+[str(folder)],capture_output=True).returncode,0)
                f.write_text(marker)
                self.assertNotEqual(subprocess.run(scan+[str(folder)],capture_output=True).returncode,0)
                f.write_text('safe')
            for name in ('C:/absolute', 'C:\\absolute', '//server/share', '../escape', 'a/../escape'):
                for kind in ('zip','tar'):
                    file=base/('test.'+kind)
                    if kind=='zip':
                        with zipfile.ZipFile(file,'w') as z: z.writestr(name,'safe')
                    else:
                        with tarfile.open(file,'w') as t:
                            data=b'safe'; i=tarfile.TarInfo(name); i.size=len(data); t.addfile(i,io.BytesIO(data))
                    self.assertNotEqual(subprocess.run(scan+[str(file)],capture_output=True).returncode,0,(name,kind))
            for kind in ('zip','tar'):
                file=base/('clean.'+kind)
                if kind=='zip':
                    with zipfile.ZipFile(file,'w') as z: z.writestr('folder/safe','safe')
                else:
                    with tarfile.open(file,'w') as t:
                        data=b'safe'; i=tarfile.TarInfo('folder/safe'); i.size=len(data); t.addfile(i,io.BytesIO(data))
                self.assertEqual(subprocess.run(scan+[str(file)],capture_output=True).returncode,0)
            (base/'link').symlink_to(base/'__pycache__',target_is_directory=True)
            self.assertNotEqual(subprocess.run(scan+[str(base)],capture_output=True).returncode,0)

class ErrorAndWorkflowTest(unittest.TestCase):
    def test_errors_and_captured_log(self):
        root=pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ['PAOS_OUTPUT']) as tmp:
            base=pathlib.Path(tmp); marker='PROFILE_CANARY_838374'; collision=base/marker; collision.write_text('x')
            env=dict(os.environ, HOME=str(base), XDG_DATA_HOME=str(base), PYTHONDONTWRITEBYTECODE='1')
            commands=[['-m','agentos','--data-dir',str(collision),'diagnostics'],['-m','agentos',marker],['scripts/scan.py','--marker','OTHER_MARKER',str(base/(marker+'missing'))]]
            logs=''
            for args in commands:
                r=subprocess.run([sys.executable,*args],cwd=root,env=env,capture_output=True,text=True)
                self.assertNotEqual(r.returncode,0); self.assertEqual(r.stdout,''); self.assertNotIn(marker,r.stderr); self.assertNotIn(str(base),r.stderr); self.assertNotIn('Traceback',r.stderr); logs+=r.stdout+r.stderr
            log=base/'ci.log'; log.write_text(logs)
            scan=[sys.executable,'scripts/scan.py','--marker',marker,str(log)]
            self.assertEqual(subprocess.run(scan,cwd=root,capture_output=True).returncode,0)
            log.write_text(logs+marker)
            self.assertNotEqual(subprocess.run(scan,cwd=root,capture_output=True).returncode,0)

    def test_workflow_defaults(self):
        root=pathlib.Path(__file__).resolve().parents[1]
        self.assertFalse((root/'.gitverse'/'workflows'/'ci.yml').exists())
        content=(root/'.github'/'workflows'/'ci.yml').read_text()
        for item in ('actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5','actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1','contents: read','persist-credentials: false','timeout-minutes: 10',"python-version: '3.14'",'PAOS_OUTPUT','mktemp -d','PYTHONDONTWRITEBYTECODE=1'):
            self.assertIn(item,content)

class ConnectionOwnershipTest(unittest.TestCase):
    def test_lifecycle_and_constructor_failure(self):
        import gc, warnings
        from agentos.store import Store
        with tempfile.TemporaryDirectory(dir=os.environ['PAOS_OUTPUT']) as tmp:
            base=pathlib.Path(tmp)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always', ResourceWarning)
                with Store(base/'ok.db') as store:
                    store.project('sample',str(base/'workspace'))
                    with self.assertRaises(ValueError): store.project('again',str(base/'workspace'))
                store.close()
                incompatible=sqlite3.connect(base/'bad.db'); incompatible.execute('PRAGMA user_version=9'); incompatible.close()
                with self.assertRaises(ValueError): Store(base/'bad.db')
                gc.collect()
                self.assertFalse([w for w in caught if issubclass(w.category,ResourceWarning)])
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always', ResourceWarning)
                leak=sqlite3.connect(':memory:'); del leak; gc.collect()
                self.assertTrue([w for w in caught if issubclass(w.category,ResourceWarning)])

class PreviewVersionTest(unittest.TestCase):
    def test_version(self):
        import agentos
        self.assertEqual(agentos.__version__, '0.3.0.dev1')
        r=subprocess.run([sys.executable,'-m','agentos','--version'],capture_output=True,text=True)
        self.assertEqual((r.returncode,r.stdout.strip()),(0,'0.3.0.dev1'))
