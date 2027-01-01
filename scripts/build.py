"""Build a pure-Python wheel and source archive without third-party packages."""
import base64, csv, gzip, hashlib, io, os, pathlib, tarfile, zipfile
root=pathlib.Path(__file__).resolve().parents[1]
allowed=['.github/workflows/ci.yml', 'CHANGELOG.md', 'CONTRIBUTING.md', 'DEPENDENCIES.md', 'LICENSE', 'README.md', 'README.ru.md', 'SECURITY.md', 'agentos/__init__.py', 'agentos/__main__.py', 'agentos/adapters.py', 'agentos/authority.py', 'agentos/cli.py', 'agentos/coordinator.py', 'agentos/localcontrol.py', 'agentos/localrunner.py', 'agentos/localteam.py', 'agentos/registry/__init__.py', 'agentos/registry/core.py', 'agentos/routing.py', 'agentos/runtime.py', 'agentos/service.py', 'agentos/store.py', 'docs/identity.md', 'docs/installation.md', 'docs/localcontrol.md', 'docs/localrunner.md', 'docs/localteam.md', 'docs/model-routing.md', 'docs/service.md', 'examples/codex-live-demo.py', 'examples/local-team-demo.py', 'examples/minimal.sh', 'examples/routing-catalog.json', 'examples/routing-request.json', 'examples/standard.sh', 'pyproject.toml', 'scripts/build.py', 'scripts/release_gate.py', 'scripts/scan.py', 'tests/test_authority.py', 'tests/test_codex_demo.py', 'tests/test_coordinator.py', 'tests/test_core.py', 'tests/test_install.py', 'tests/test_localcontrol.py', 'tests/test_localrunner.py', 'tests/test_localteam.py', 'tests/test_privacy.py', 'tests/test_registry.py', 'tests/test_routing.py', 'tests/test_runtime.py', 'tests/test_service.py']
EXECUTABLES={'examples/codex-live-demo.py','examples/local-team-demo.py'}
METADATA=b'Metadata-Version: 2.4\nName: agentos-local\nVersion: 0.3.0.dev1\nRequires-Python: >=3.9\nLicense-Expression: MIT\nLicense-File: LICENSE\nSummary: Local task ledger\nAuthor: ifox777\n\n'


def source_files():
    files = [root / name for name in allowed]
    for path in files:
        if not path.is_file() or path.is_symlink():
            raise ValueError('missing or unsafe allowlisted file')
        parent = path.parent
        while parent != root:
            if parent.is_symlink():
                raise ValueError('symlink in allowlisted path')
            parent = parent.parent
    return files


def write_source(path, files, prefix='', pkg_info=False):
    with path.open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as gz:
            with tarfile.open(fileobj=gz,mode='w',format=tarfile.PAX_FORMAT) as archive:
                def add(name,data,mode):
                    info=tarfile.TarInfo(prefix+name)
                    info.size=len(data); info.mode=mode; info.uid=info.gid=0
                    info.uname=info.gname=''; info.mtime=0
                    archive.addfile(info,io.BytesIO(data))
                for member in files:
                    name=member.relative_to(root).as_posix()
                    add(name,member.read_bytes(),0o755 if name in EXECUTABLES else 0o644)
                if pkg_info:
                    add('PKG-INFO',METADATA,0o644)

def build(out):
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    files=source_files()
    wheel=out/'agentos_local-0.3.0.dev1-py3-none-any.whl'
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
        info='agentos_local-0.3.0.dev1.dist-info/'
        add(info+'METADATA',METADATA)
        add(info+'licenses/LICENSE',(root/'LICENSE').read_bytes())
        add(info+'WHEEL',b'Wheel-Version: 1.0\nGenerator: agentos-build\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        add(info+'entry_points.txt',b'[console_scripts]\nagentos = agentos.cli:main\nagentos-team = agentos.localteam:main\n')
        output=io.StringIO(newline=''); writer=csv.writer(output,lineterminator='\n'); writer.writerows(records); writer.writerow((info+'RECORD','',''))
        write_member(info+'RECORD',output.getvalue().encode())
    write_source(out/'candidate.tar.gz',files)
    for p in (wheel,out/'candidate.tar.gz'):
        print(hashlib.sha256(p.read_bytes()).hexdigest(),p.name)
    return wheel.name


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    return build(wheel_directory)


def get_requires_for_build_wheel(config_settings=None):
    return []


def build_sdist(sdist_directory, config_settings=None):
    out=pathlib.Path(sdist_directory)
    out.mkdir(parents=True,exist_ok=True)
    name='agentos_local-0.3.0.dev1.tar.gz'
    write_source(out/name,source_files(),prefix='agentos_local-0.3.0.dev1/',pkg_info=True)
    return name


def get_requires_for_build_sdist(config_settings=None):
    return []


if __name__ == '__main__':
    build(os.environ['PAOS_OUTPUT'])
