#!/usr/bin/env python3
"""Create installation-only random secrets. No hard-coded admin password."""
import os
import secrets
from pathlib import Path
root = Path(__file__).resolve().parents[1]
p = root / '.env'
if p.exists():
    raise SystemExit('已存在 .env，未覆盖。保留原密钥与数据库；如需恢复管理员密码请看安装文档。')
content = '\n'.join([
    '# 仅本机保存；不要上传或发送此文件。',
    'APP_SECRET_KEY=' + secrets.token_hex(32),
    'ADMIN_EMAIL=admin@example.local',
    'ADMIN_PASSWORD=Sh9_' + secrets.token_hex(16),
    'PUBLIC_BASE_URL=http://127.0.0.1:8080',
    'BIND_ADDRESS=127.0.0.1',
    'HTTP_PORT=8080',
    'SESSION_COOKIE_SECURE=false',
    'DEMO_SEED=false',
    'ALIPAY_ENABLED=false',
    'WECHAT_ENABLED=false',
    'PAYPAL_ENABLED=false',
    'BEPUSDT_ENABLED=false',
    'BEPUSDT_API_URL=',
    'BEPUSDT_API_TOKEN=',
    'BEPUSDT_ALLOW_LOCAL_HTTP=false',
    'SEO_INDEXING_ENABLED=false',
    'INDEXNOW_ENABLED=false',
    'INDEXNOW_KEY=',
    'MAIL_ENABLED=false',
    'MAIL_FROM=',
    'SMTP_HOST=',
    'SMTP_PORT=587',
    'SMTP_SECURITY=starttls',
    'SMTP_USERNAME=',
    'SMTP_PASSWORD=',
    'MAIL_INCLUDE_DELIVERY=false',
    '',
])
fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w', encoding='utf-8') as f: f.write(content)
print('已生成权限0600的 .env；首次管理员邮箱与随机密码保存在其中，未输出密码。')
print('下一步：docker compose up -d --build；前台 http://127.0.0.1:8080；后台 /admin。')
