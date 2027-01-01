"""Run local privacy checks; missing independent external checks block release."""
import argparse, subprocess, sys
class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "error: invalid arguments\n")
p=SafeParser(); p.add_argument('--marker',action='append',required=True); p.add_argument('--external-verified',action='store_true'); p.add_argument('paths',nargs='+'); a=p.parse_args()
cmd=[sys.executable,'scripts/scan.py']
for m in a.marker: cmd += ['--marker',m]
result=subprocess.run(cmd+a.paths,check=False)
if result.returncode: sys.exit(result.returncode)
print('release blocked: external checks require independent evidence; boolean attestation is insufficient',file=sys.stderr); sys.exit(1)
