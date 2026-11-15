"""Exercise both native Windows bundles' file IPC using read-only discovery."""
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

root = Path(sys.argv[1])
results = []
for name in ('NoiseDetectTool.exe', 'NoiseDetectTool_Debug.exe'):
    binary = root / 'dist' / name
    source = root / 'logs' / (name + '.request.json')
    reply_path = root / 'logs' / (name + '.reply.json')
    if reply_path.exists():
        raise RuntimeError('Refusing to reuse a previous reply; choose fresh smoke files')
    source.write_text(json.dumps({'operation': 'list'}), encoding='utf-8')
    started = time.monotonic()
    process = subprocess.run([str(binary), '--dac-worker', str(source), str(reply_path)],
                             capture_output=True, timeout=90)
    reply = json.loads(reply_path.read_text(encoding='utf-8')) if reply_path.exists() else None
    with binary.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    result = {'binary': name, 'bytes': binary.stat().st_size,
              'sha256': digest,
              'returncode': process.returncode, 'seconds': time.monotonic()-started,
              'reply': reply, 'stderr': process.stderr.decode(errors='replace')[-2000:]}
    results.append(result)
    (root / 'logs' / 'packaged-smoke.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    if process.returncode or not isinstance(reply, dict) or reply.get('ok') is not True or not isinstance(reply.get('value'), list):
        raise RuntimeError('Packaged read-only discovery failed: ' + name)
print(json.dumps(results, ensure_ascii=False, indent=2))
