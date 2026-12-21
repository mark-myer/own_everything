"""The dashboard behind a tunnel or reverse proxy: with a password set, any https address opens it after signing in, and nothing before.
Served from this checkout on throw-away data: one loopback listener, asked with a public Host as a tunnel passes it on.
  T1  no password: another Host is refused, as before
  T2  a password set, not signed in: the sign-in page, no data, no write
  T3  signing in: a wrong password, another site's form and too many tries are refused; the right one sets a Secure cookie; only a hash is kept
  T4  the signed-in browser works as this computer does (pairing links with the public address too); another Origin, http and a missing token are refused
  T5  a paired device at the public address keeps the Wi-Fi's rules
  T6  this computer needs no password; a sign-in ends when it expires, when it is removed and when the password changes
Run: python3 v10/study/check_public_address.py"""
import http.client
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlencode

WORK = Path(__file__).resolve().parents[1] / 'work'
NAME = 'board.example.com'; SITE = 'https://' + NAME; SECRET = 'correct horse & battery é'
tmp = Path(tempfile.mkdtemp(prefix='public-address-'))
os.environ.update(BOARD_CONFIG=str(tmp / 'none.env'), BOARD_WORK_DATA=str(tmp / 'data'), BOARD_WORK_EVENTS=str(tmp / 'events.jsonl'), BOARD_CONSOLE='off')
sys.path.insert(0, str(WORK))
import common as W  # noqa: E402
import projects as P  # noqa: E402
import serve  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

fails = []


def check(name, ok, why=''):
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(why)), flush=True)
    if not ok: fails.append(name)


P.initialize()
srv = ThreadingHTTPServer(('127.0.0.1', 0), serve.Handler); srv.daemon_threads = True; srv.lan = False
threading.Thread(target=srv.serve_forever, daemon=True).start()
LOCAL = '127.0.0.1:%d' % srv.server_address[1]


def call(method, path, body=None, host=NAME, ip='203.0.113.7', **headers):
    c = http.client.HTTPConnection('127.0.0.1', srv.server_address[1], timeout=60)
    h = {'Host': host, 'CF-Connecting-IP': ip}; h.update({k.replace('_', '-'): v for k, v in headers.items()})
    c.request(method, path, body, h)
    r = c.getresponse(); data = r.read().decode('utf-8', 'replace'); c.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, data


FORM = dict(Content_Type='application/x-www-form-urlencoded', Origin=SITE, Sec_Fetch_Site='same-origin')
JS = dict(Content_Type='application/json', X_Board_Token=serve.TOKEN, Origin=SITE, Sec_Fetch_Site='same-origin')
login = lambda pw, **kw: call('POST', '/login', urlencode({'password': pw}), **{**FORM, **kw})
opens = lambda key: call('GET', '/projects', Cookie=key)[0] == 200

# T1
st, _, body = call('GET', '/projects')
check('T1 no password: refused, and it says how', st == 403 and 'log.py password' in body, (st, body[:160]))
check('T1 no password: no sign-in', login(SECRET)[0] == 403)
for bad in ('', 'short', 'x' * 201):
    try: W.password_set(bad); check('T1 refused as a password: %d characters' % len(bad), False)
    except ValueError: check('T1 refused as a password: %d characters' % len(bad), not W.password_on())

# T2
W.password_set(SECRET)
for path in ('/', '/projects', '/p/folding-board/', '/projects/list', '/logins', '/workshop', '/anything'):
    st, _, body = call('GET', path)
    check('T2 the sign-in page: %s' % path, st == 403 and 'action="/login"' in body and serve.TOKEN not in body, (st, body[:120]))
for path in ('/api/state', '/api/devices', '/api/settings'):
    st, _, body = call('GET', path)
    check('T2 no data: %s' % path, st == 403 and json.loads(body) == dict(error='not signed in'), (st, body[:120]))
for path in ('/api/devices/pair', '/api/console/send', '/api/restart', '/api/compute/target', '/logins/save'):
    st, _, body = call('POST', path, '{}', **JS)
    check('T2 no write: %s' % path, st == 403 and 'not signed in' in body, (st, body[:120]))

# T3
st, hd, body = login('wrong password')
check('T3 a wrong password', st == 403 and 'not right' in body and 'set-cookie' not in hd, st)
for what, kw in (('another site', dict(Origin='https://evil.example')), ('cross-site', dict(Sec_Fetch_Site='cross-site')), ('http', dict(Origin='http://' + NAME))):
    st, hd, _ = login(SECRET, **kw); check('T3 refused: %s' % what, st == 403 and 'set-cookie' not in hd, st)
st, hd, _ = login(SECRET); cookie = hd.get('set-cookie') or ''; key = cookie.split(';')[0]
check('T3 the right one signs in', st == 303 and hd.get('location') == '/' and all(x in cookie for x in ('HttpOnly', 'SameSite=Strict', 'Secure')), (st, cookie[-80:]))
for _ in range(5): login('wrong password', ip='198.51.100.9')
check('T3 5 wrong ones: that address waits', login(SECRET, ip='198.51.100.9')[0] == 429)
check('T3 another address does not', login(SECRET, ip='198.51.100.10')[0] == 303)
kept = ''.join(f.read_text('utf-8', 'replace') for f in tmp.rglob('*') if f.is_file())
check('T3 neither the password nor the key is kept', SECRET not in kept and key.split('=')[1] not in kept)
check('T3 the hash is for this user only', os.stat(W.PASSWORD).st_mode & 0o777 == 0o600)

# T4
st, _, body = call('GET', '/projects', Cookie=key)
check('T4 the Projects page opens', st == 200 and serve.TOKEN in body, st)
st, _, body = call('GET', '/api/devices', Cookie=key); d = json.loads(body)
check('T4 with this computer\'s rights, known by its address', st == 200 and d['mac'] is True and any(x['id'] == d['me'] and x['ip'] == '203.0.113.7' for x in d['devices']) and 'hash' not in body, body[:200])
sel = json.dumps(dict(parts=[]))
st, _, body = call('POST', '/api/selection', sel, Cookie=key, **JS)
check('T4 a write from the page works', st == 200, (st, body[:160]))
for what, kw in (('another site', dict(Origin='https://evil.example')), ('http', dict(Origin='http://' + NAME)), ('no token', dict(X_Board_Token=''))):
    check('T4 refused: %s' % what, call('POST', '/api/selection', sel, Cookie=key, **{**JS, **kw})[0] == 403)
st, _, body = call('GET', '/logins', Cookie=key)
check('T4 supplier logins can be changed here', st == 200 and json.loads(body)['here'] is True, (st, body[:160]))
st, _, body = call('POST', '/api/devices/pair', '{}', Cookie=key, **JS); link = json.loads(body).get('links', [''])[0]
check('T4 a pairing link with the public address', st == 201 and link.startswith(SITE + '/pair?code='), (st, link[:50]))

# T5
st, hd, _ = call('POST', '/pair', 'code=' + link.split('code=')[-1], **FORM); phone = (hd.get('set-cookie') or '').split(';')[0]
check('T5 a device pairs, with a Secure cookie', st == 200 and 'Secure' in (hd.get('set-cookie') or ''), st)
check('T5 it opens the pages', opens(phone))
for path in ('/api/devices/pair', '/logins/save', '/api/compute/target'):
    check('T5 not from a paired device: %s' % path, call('POST', path, '{}', Cookie=phone, **JS)[0] == 403)

# T6
check('T6 this computer needs no password', call('GET', '/projects', host=LOCAL)[0] == 200)
me = next(x for x in W.devices() if x['id'] == d['me']); real = W.time.time
W.time.time = lambda: me['exp'] + 1
try: check('T6 a sign-in ends after 30 days', W.device_of(key.split('=')[1]) is None and not W.device_alive(me['id']) and W.device_of(phone.split('=')[1]) is not None)
finally: W.time.time = real
check('T6 before that it opens', opens(key)); W.revoke(me['id']); check('T6 a removed one does not', not opens(key))
key = login(SECRET)[1]['set-cookie'].split(';')[0]; check('T6 signed in again', opens(key))
W.password_set('another long password')
check('T6 a new password signs every browser out, a paired device stays', not opens(key) and opens(phone))
check('T6 the old password is refused', login(SECRET, ip='198.51.100.11')[0] == 403)
W.password_set(None)
check('T6 no password: the address is closed', not opens(phone))

print('ALL PASS' if not fails else '%d FAILED' % len(fails)); sys.exit(bool(fails))
