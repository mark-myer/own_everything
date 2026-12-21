"""The dashboard behind a tunnel or reverse proxy (BOARD_PUBLIC_HOST): the public name opens it for paired devices only, never as this computer.
Served from this checkout on throw-away data: one loopback listener, asked with the public Host as a tunnel passes it on.
  T1  the setting: https:// and a closing / are dropped; anything but a full host name (localhost, an address, a port) is no public name
  T2  the public name without pairing: no page, no data, no write
  T3  the pairing link has the public name; it pairs over https (a Secure cookie), and the device is known by the address the tunnel names
  T4  the paired browser: pages open and a write from the page works; another site's Origin, http and a missing token are refused
  T5  what stays on this computer stays there: pairing links, logins, servers
  T6  another Host is refused as before, and so is the public name while the setting is empty; this computer needs no pairing
Run: python3 v10/study/check_public_address.py"""
import http.client
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

WORK = Path(__file__).resolve().parents[1] / 'work'
NAME = 'board.example.com'
tmp = Path(tempfile.mkdtemp(prefix='public-address-'))
os.environ.update(BOARD_CONFIG=str(tmp / 'none.env'), BOARD_WORK_DATA=str(tmp / 'data'), BOARD_WORK_EVENTS=str(tmp / 'events.jsonl'), BOARD_CONSOLE='off',
                  BOARD_PUBLIC_HOST='https://Board.Example.com/')
sys.path.insert(0, str(WORK))
import common as W  # noqa: E402
import local_settings as LS  # noqa: E402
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
PORT = srv.server_address[1]


def call(method, path, body=None, host=NAME, **headers):
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=60)
    h = {'Host': host, 'CF-Connecting-IP': '203.0.113.7'}; h.update({k.replace('_', '-'): v for k, v in headers.items()})
    c.request(method, path, body, h)
    r = c.getresponse(); data = r.read().decode('utf-8', 'replace'); c.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, data


# T1
check('T1 the name without https:// and /', W.PUBLIC_HOST == NAME, W.PUBLIC_HOST)
for bad in ('localhost', '127.0.0.1', 'localhost:8765', 'board.example.com:443', 'a b.com', 'http://board.example.com', ''):
    os.environ['BOARD_PUBLIC_HOST'] = bad
    check('T1 no public name: %r' % bad, LS.public_host() == '', LS.public_host())

# T2
for path in ('/', '/projects', '/p/folding-board/', '/api/state', '/api/devices', '/projects/list', '/logins', '/workshop'):
    st, _, body = call('GET', path)
    check('T2 not paired: %s' % path, st == 403 and serve.TOKEN not in body and len(body) < 9000 and ('not paired' in body.lower() or 'Scan a fresh QR code' in body), (st, body[:120]))
JS = dict(Content_Type='application/json', X_Board_Token=serve.TOKEN, Origin='https://' + NAME, Sec_Fetch_Site='same-origin')
for path in ('/api/devices/pair', '/api/console/send', '/api/restart', '/api/settings'):
    st, _, body = call('POST', path, '{}', **JS)
    check('T2 not paired: a write to %s' % path, st == 403 and 'not paired' in body, (st, body[:120]))

# T3
code, _ = W.pair_code(); link = W.pair_links(code)[0]
check('T3 the pairing link has the public name', link == 'https://%s/pair?code=%s' % (NAME, code), link)
st, _, body = call('GET', '/pair?code=' + code)
check('T3 the link shows PAIR THIS DEVICE', st == 200 and 'PAIR THIS DEVICE' in body and 'Wi-Fi' not in body, st)
st, hd, _ = call('POST', '/pair', 'code=' + code, Content_Type='application/x-www-form-urlencoded', Origin='https://' + NAME, Sec_Fetch_Site='same-origin')
cookie = hd.get('set-cookie') or ''
check('T3 paired, with a Secure cookie', st == 200 and cookie.startswith(W.DEV_COOKIE + '=') and cookie.endswith('; Secure'), (st, cookie[-60:]))
check('T3 the address the tunnel names', [d['ip'] for d in W.devices()] == ['203.0.113.7'], W.devices())
key = cookie.split(';')[0]

# T4
st, _, body = call('GET', '/projects', Cookie=key)
check('T4 the Projects page opens', st == 200 and serve.TOKEN in body, st)
st, _, body = call('GET', '/api/devices', Cookie=key)
check('T4 the browser is a device, not this computer', st == 200 and json.loads(body)['mac'] is False and json.loads(body)['me'], (st, body[:120]))
sel = json.dumps(dict(parts=[]))
write = lambda **kw: call('POST', '/api/selection', sel, **dict(JS, Cookie=key, **kw))
st, _, body = write()
check('T4 a write from the page works', st == 200, (st, body[:160]))
for what, kw in (('another site', dict(Origin='https://evil.example')), ('http', dict(Origin='http://' + NAME)), ('no token', dict(X_Board_Token=''))):
    st, _, _ = call('POST', '/api/selection', sel, **{**JS, 'Cookie': key, **kw})
    check('T4 refused: %s' % what, st == 403, st)

# T5
for path in ('/api/devices/pair', '/logins/save', '/api/compute/target'):
    st, _, body = call('POST', path, '{}', **dict(JS, Cookie=key))
    check('T5 only on this computer: %s' % path, st == 403, (st, body[:160]))

# T6
local = '127.0.0.1:%d' % PORT
st, _, _ = call('GET', '/projects', host=local)
check('T6 this computer needs no pairing', st == 200, st)
st, _, body = call('GET', '/projects', host='other.example.com', Cookie=key)
check('T6 another Host is refused', st == 403 and 'BOARD_PUBLIC_HOST' in body, (st, body[:120]))
W.PUBLIC_HOST = ''
st, _, body = call('GET', '/projects', Cookie=key)
check('T6 no setting: the public name is refused', st == 403 and 'BOARD_PUBLIC_HOST' in body, (st, body[:120]))
check('T6 no setting: the links are the Wi-Fi\'s', len(W.pair_links('x')) == 2 and all(x.startswith('http://') for x in W.pair_links('x')))

print('ALL PASS' if not fails else '%d FAILED' % len(fails)); sys.exit(bool(fails))
