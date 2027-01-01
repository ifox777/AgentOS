"""Build a pure-Python wheel and source archive without third-party packages."""
import base64, csv, gzip, hashlib, io, os, pathlib, tarfile, zipfile
root=pathlib.Path(__file__).resolve().parents[1]
out=pathlib.Path(os.environ['PAOS_OUTPUT']); out.mkdir(parents=True,exist_ok=True)
allowed=['.github/workflows/ci.yml','CHANGELOG.md','CONTRIBUTING.md','DEPENDENCIES.md','LICENSE','README.md','SECURITY.md','agentos/__init__.py','agentos/__main__.py','agentos/adapters.py','agentos/cli.py','agentos/store.py','agentos/runtime.py','agentos/routing.py','agentos/coordinator.py','agentos/registry/__init__.py','agentos/registry/core.py','examples/minimal.sh','examples/standard.sh','examples/codex-live-demo.py','scripts/build.py','scripts/release_gate.py','scripts/scan.py','tests/test_core.py','tests/test_privacy.py','tests/test_runtime.py','tests/test_registry.py','tests/test_routing.py','tests/test_coordinator.py','tests/test_codex_demo.py','docs/model-routing.md','examples/routing-catalog.json','examples/routing-request.json']
files=[root/name for name in allowed]
if any(not p.is_file() or p.is_symlink() for p in files): raise ValueError('missing or unsafe allowlisted file')
wheel=out/'agentos_local-0.2.0.dev1-py3-none-any.whl'
records=[]
with zipfile.ZipFile(wheel,'w',zipfile.ZIP_DEFLATED) as z:
    def write_member(name,data):
        # ZIP timestamps cannot predate 1980; use its earliest representable time.
        member=zipfile.ZipInfo(name, date_time=(1980,1,1,0,0,0))
        member.create_system=3
        member.external_attr=0o100644 << 16
        member.compress_type=zipfile.ZIP_DEFLATED
        member.extra=b''
        member.comment=b''
        z.writestr(member,data,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    def add(name,data):
        write_member(name,data)
        records.append((name,'sha256='+base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('='),str(len(data))))
    for p in files:
        name=p.relative_to(root).as_posix()
        if name.startswith('agentos/') and name.endswith('.py'): add(name,p.read_bytes())
    info='agentos_local-0.2.0.dev1.dist-info/'
    add(info+'METADATA',b'Metadata-Version: 2.4\nName: agentos-local\nVersion: 0.2.0.dev1\nRequires-Python: >=3.9\nLicense-Expression: MIT\nLicense-File: LICENSE\nSummary: Local task ledger\n\n')
    add(info+'licenses/LICENSE',(root/'LICENSE').read_bytes())
    add(info+'WHEEL',b'Wheel-Version: 1.0\nGenerator: agentos-build\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
    add(info+'entry_points.txt',b'[console_scripts]\nagentos = agentos.cli:main\n')
    output=io.StringIO(newline=''); writer=csv.writer(output,lineterminator='\n'); writer.writerows(records); writer.writerow((info+'RECORD','',''))
    write_member(info+'RECORD',output.getvalue().encode())
with (out/'candidate.tar.gz').open('wb') as raw:
    with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as gz:
        with tarfile.open(fileobj=gz,mode='w') as t:
            for p in files:
                info=t.gettarinfo(str(p),arcname=p.relative_to(root).as_posix()); info.uid=info.gid=0; info.uname=info.gname=''; info.mtime=0
                with p.open('rb') as f: t.addfile(info,f)
for p in (wheel,out/'candidate.tar.gz'):
    print(hashlib.sha256(p.read_bytes()).hexdigest(),p.name)
