#!/usr/bin/env python3
"""Keep the current release sandbox image cached: runner prunes unused agentflow-img-* images."""
import hashlib, json, pathlib, subprocess, sys

def mysql(sql):
    env = {}
    for line in pathlib.Path('/opt/LoopForge/.env').read_text().splitlines():
        if line.startswith('LOOPFORGE_DB_ROOT_PASSWORD='):
            env['PW'] = line.split('=', 1)[1].strip()
    p = subprocess.run(['docker', 'exec', '-i', 'loopforge-mysql-1', 'mysql', '-uroot', '-p'+env['PW'],
                        '--default-character-set=utf8mb4', '-N', '--raw', 'loopforge'],
                       input=sql.encode(), capture_output=True)
    if p.returncode != 0:
        print(p.stderr.decode()[:300], file=sys.stderr); sys.exit(1)
    return p.stdout.decode().strip()

def main():
    raw = mysql("select json_unquote(json_extract(payload,'$.dockerfile.content')), payload from sandboxes where id='release-java17';")
    if not raw:
        print('sandbox profile not found'); return
    payload = json.loads(raw.split('\t', 1)[1]) if '\t' in raw else json.loads(raw)
    df = payload.get('dockerfile') or {}
    b = (df.get('content') or '').encode() + b'\0'
    files = df.get('files') or {}
    for name in sorted(files):
        b += name.encode() + b'\0' + files[name].encode() + b'\0'
    tag = 'agentflow-img-' + hashlib.sha256(b).hexdigest()[:16]
    if subprocess.run(['docker', 'image', 'inspect', tag], capture_output=True).returncode != 0:
        print('image missing:', tag)
        return
    ps = subprocess.run(['docker', 'ps', '-a', '--filter', 'name=^lf-img-keep$', '--format', '{{.Image}} {{.Status}}'], capture_output=True, text=True).stdout.strip()
    if ps.startswith(tag) and 'Up' in ps:
        print('keep ok', tag); return
    subprocess.run(['docker', 'rm', '-f', 'lf-img-keep'], capture_output=True)
    r = subprocess.run(['docker', 'run', '-d', '--name', 'lf-img-keep', tag, 'sleep', '86400'], capture_output=True, text=True)
    print('keep started', tag, r.returncode, r.stderr.strip()[:120])

if __name__ == '__main__':
    main()
