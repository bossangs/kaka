"""Shared public helpers and API error compatibility surface."""
import hashlib
import re
from datetime import datetime, timedelta, timezone

class APIError(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status

def utc(offset=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset)).replace(microsecond=0).isoformat()
def digest(value): return hashlib.sha256(str(value).encode()).hexdigest()
def truth(value): return str(value).lower() in ('1', 'true', 'yes')
def text(value, limit=500):
    if not isinstance(value, str): raise APIError('字段必须是文本')
    if len(value) > limit: raise APIError('文本过长')
    return value.strip()
def number(value, low=0, high=100000000):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high: raise APIError('整数范围不合法')
    return value
def email(value):
    value = text(value, 254).lower()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value): raise APIError('邮箱格式不正确')
    return value
def password(value):
    value = text(value, 256)
    if len(value) < 12 or not all(re.search(p, value) for p in ('[a-z]', '[A-Z]', '[0-9]')): raise APIError('密码至少12位，包含大小写字母和数字')
    return value
