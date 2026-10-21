from pathlib import Path
from textwrap import dedent
src = Path('shop/__init__.py').read_text().splitlines()

def block(start, end):
    # source line numbers are 1-based and include the existing 4-space factory indent
    return dedent('\n'.join(src[start-1:end]))

header = '''"""Route registration module extracted from the original application factory."""
from __future__ import annotations
from flask import request, session, g, render_template, jsonify, Response
from werkzeug.security import check_password_hash, generate_password_hash
import csv, io, json, hashlib, hmac, os, re, secrets, sqlite3, time
from datetime import datetime, timezone
from urllib.parse import urlsplit
from . import payments

def register(app, services):
    ns = dict(services.namespace)
    ns.update(app=app, services=services)
    # Route source is executed in this module namespace so handlers retain the
    # same closure dependencies while each feature owns its registration.
'''
mods = {
    'auth.py': (304, 335),
    'catalog.py': (283, 361),
    'orders.py': (362, 474),
    'payment_routes.py': (475, 545),
    'admin.py': (546, 719),
}
for name, (start,end) in mods.items():
    code = header + '\n    exec(' + repr(block(start,end)) + ', ns, ns)\n'
    if name == 'payment_routes.py':
        code += '    services.apply_payment_event = ns["apply_event"]\n'
        code += '    services.namespace.update(ns)\n'
    elif name == 'orders.py':
        code += '    services.namespace.update(ns)\n'
    elif name == 'admin.py':
        code += '    services.namespace.update(ns)\n'
    Path('shop/'+name).write_text(code)
