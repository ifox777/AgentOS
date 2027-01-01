"""Offline recursive scanner. Refuses unsafe archives and unknown Git inspection errors."""
import argparse, io, os, pathlib, re, stat, subprocess, sys, tarfile, zipfile
class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "error: invalid arguments\n")
p=SafeParser(); p.add_argument('--marker',action='append',required=True); p.add_argument('--git-objects',action='store_true'); p.add_argument('paths',nargs='+'); a=p.parse_args()
markers=[x for x in a.marker if x]
if not markers: sys.exit('error: at least one non-empty marker is required')
patterns=[re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'), re.compile(rb'(?i)(?:api[_-]?key|password|secret|token)\s*[:=]\s*["\x27]?[A-Za-z0-9_\-/+=]{16,}')]
def check(name,data,depth=0):
    if depth>8 or len(data)>64*1024*1024: raise ValueError('archive limit exceeded')
    normalized=name.replace('\\','/')
    if (not normalized or normalized.startswith('/') or re.match(r'^[A-Za-z]:', normalized) or any(part in ('', '.', '..') for part in normalized.rstrip('/').split('/'))): raise ValueError('unsafe path')
    variants=[name.encode(),data]
    for encoding in ('utf-16le','utf-16be'):
        try: variants.append(data.decode(encoding).encode())
        except UnicodeError: pass
    if any(m.encode() in v for m in markers for v in variants) or any(p.search(v) for p in patterns for v in variants): raise ValueError('marker or secret detected')
    f=io.BytesIO(data)
    if zipfile.is_zipfile(f):
        with zipfile.ZipFile(f) as z:
            for i in z.infolist():
                mode=i.external_attr >> 16
                if stat.S_ISLNK(mode) or (mode and stat.S_IFMT(mode) not in (0,stat.S_IFREG,stat.S_IFDIR)): raise ValueError('unsafe zip member')
                check(i.filename, i.comment,depth+1)
                if not i.is_dir():
                    if i.file_size>64*1024*1024: raise ValueError('archive limit exceeded')
                    check(i.filename,z.read(i),depth+1)
        return
    f.seek(0)
    try:
        with tarfile.open(fileobj=f,mode='r:*') as t:
            for m in t:
                check(m.name,(m.linkname+' '+m.uname+' '+m.gname+' '+str(m.pax_headers)).encode(),depth+1)
                if m.isdir(): continue
                if not m.isfile() or m.size>64*1024*1024: raise ValueError('unsafe tar member')
                check(m.name,t.extractfile(m).read(),depth+1)
    except tarfile.ReadError: pass
def scan(path):
    if path.is_symlink(): raise ValueError('symlink is not allowed')
    if path.is_dir():
        for f in path.rglob('*'):
            if f.is_symlink(): raise ValueError('symlink is not allowed')
            if f.is_file(): check(f.relative_to(path).as_posix(),f.read_bytes())
        if a.git_objects and (path/'.git').exists():
            env={'PATH':os.defpath,'HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_NO_REPLACE_OBJECTS':'1'}
            def git(*args): return subprocess.run(['git','-C',str(path),*args],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True).stdout
            check('git-refs',git('show-ref') if git('for-each-ref','--format=%(refname)') else b'')
            for line in git('cat-file','--batch-all-objects','--batch-check=%(objectname)').splitlines():
                check('git-object',git('cat-file','-p',line.decode()))
    else: check(path.name,path.read_bytes())
try:
    for x in a.paths: scan(pathlib.Path(x))
except (OSError,ValueError,tarfile.TarError,zipfile.BadZipFile,subprocess.CalledProcessError):
    print('error: scan failed',file=sys.stderr); sys.exit(1)
print('scan passed for supplied markers; external checks unverified')
