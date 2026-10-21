#!/usr/bin/env python3
"""Package source only, never local credentials, databases or container volumes."""
from pathlib import Path
import hashlib
import sys
import zipfile

root = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else root.parent / 'starharbor-store-docker.zip'
root_files = {'Dockerfile','compose.yaml','requirements.txt','README.md','LICENSE','.gitignore','.dockerignore','.env.example','payment.env.example','seo.env.example','bepusdt.env.example','mail.env.example','SPEC.md'}
folders = {'shop','templates','static','docs','scripts','tests','evidence','examples'}
blocked = {'__pycache__','.pytest_cache','.git','node_modules','.venv','data','backups'}
files = []
for path in root.rglob('*'):
    if not path.is_file(): continue
    rel = path.relative_to(root)
    if any(part in blocked for part in rel.parts): continue
    if len(rel.parts) == 1 and rel.name not in root_files: continue
    if len(rel.parts) > 1 and rel.parts[0] not in folders: continue
    if path.suffix.lower() in {'.pyc','.db','.sqlite','.sqlite3','.pem','.key'} or rel.name == '.env': continue
    files.append((rel.as_posix(),path.read_bytes()))
files.sort()
required = ['compose.yaml','Dockerfile','.env.example','shop/__init__.py','shop/schema.sql','shop/payments.py','shop/seo.py','templates/index.html','templates/admin.html','docs/INSTALL.md','docs/API.md','docs/PAYMENTS.md','docs/SEO.md','docs/EXTENDING.md','docs/TEST-RESULTS.md','shop/bepusdt.py','bepusdt.env.example','docs/BEPUSDT.md','docs/EXTERNAL-SALES.md','examples/signed-request.sh','examples/make_curl_config.py','mail.env.example','shop/mailer.py','shop/mail_worker.py','docs/EMAIL.md','tests/test_mailer.py','tests/test_mail_smtp.py']
names = {name for name,_ in files}
missing = set(required) - names
if missing: raise SystemExit('不完整，未打包：'+', '.join(sorted(missing)))
manifest = ''.join(hashlib.sha256(data).hexdigest()+'  '+name+'\n' for name,data in files)
with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
    for name,data in files:
        archive.writestr('starharbor-store/'+name,data)
    archive.writestr('starharbor-store/MANIFEST.sha256',manifest)
with zipfile.ZipFile(out) as archive:
    assert archive.testzip() is None
    assert not any(name.endswith('/.env') or name.endswith('.db') for name in archive.namelist())
sha = hashlib.sha256(out.read_bytes()).hexdigest()
out.with_suffix(out.suffix+'.sha256').write_text(sha+'  '+out.name+'\n')
print(f'已验证 ZIP：{out}，{len(files)+1}个文件，{out.stat().st_size}字节')
print('SHA256 '+sha)
