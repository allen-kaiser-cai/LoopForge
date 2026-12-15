#!/usr/bin/env python3
"""Keep cached sandbox images that the runner would otherwise prune."""
import hashlib, json, pathlib, subprocess, sys
PROFILES = {"release-java17": "lf-img-keep", "generic-docker": "lf-img-keep-generic"}
def mysql(sql):
    pw = ""
    for line in pathlib.Path('/opt/LoopForge/.env').read_text().splitlines():
        if line.startswith('LOOPFORGE_DB_ROOT_PASSWORD='):
            pw = line.split('=', 1)[1].strip()
    p = subprocess.run(['docker', 'exec', '-i', 'loopforge-mysql-1', 'mysql', '-uroot', '-p'+pw, '-N', '--raw', '--default-character-set=utf8mb4', 'loopforge'], input=sql.encode(), capture_output=True)
    if p.returncode != 0:
        print(p.stderr.decode()[:200], file=sys.stderr); return ""
    return p.stdout.decode().strip()
def main():
    for prof, name in PROFILES.items():
        raw = mysql(f"select payload from sandboxes where id='{prof}';")
        if not raw:
            continue
        payload = json.loads(raw)
        df = payload.get('dockerfile') or {}
        b = (df.get('content') or '').encode() + b'\0'
        for k in sorted(df.get('files') or {}):
            b += k.encode() + b'\0' + df['files'][k].encode() + b'\0'
        tag = 'agentflow-img-' + hashlib.sha256(b).hexdigest()[:16]
        if subprocess.run(['docker', 'image', 'inspect', tag], capture_output=True).returncode != 0:
            print('image missing', prof, tag); continue
        ps = subprocess.run(['docker', 'ps', '-a', '--filter', 'name=^'+name+'$', '--format', '{{.Image}} {{.Status}}'], capture_output=True, text=True).stdout.strip()
        if ps.startswith(tag) and 'Up' in ps:
            continue
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
        r = subprocess.run(['docker', 'run', '-d', '--name', name, tag, 'sleep', '86400'], capture_output=True, text=True)
        print('keep', prof, tag, r.returncode)
if __name__ == '__main__':
    main()
