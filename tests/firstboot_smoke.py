import os,time,ssl,urllib.request,urllib.error,json,pathlib
from urllib.parse import urlsplit
home=pathlib.Path.home()
ctx=ssl._create_unverified_context()
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ctx))
for _ in range(90):
    if (home/'setup-token').exists(): break
    time.sleep(.5)
url=(home/'panel-url').read_text().strip()
token=(home/'setup-token').read_text().strip()
assert b'Configurar Atomic Market' in opener.open(url).read()
data={'password':'LocalPanel-Test2026','rpc':'Operation-Rpc-2026!','minimum':'.001','maximum':'.02','spread':'1','config':''}
if os.environ.get('TEST_IMPORT'): data['config']=pathlib.Path('/opt/atomic-market/deploy/default.toml').read_text()
def post(tok):
    req=urllib.request.Request(url+'setup',json.dumps(data).encode(),headers={'X-Setup':tok})
    return opener.open(req)
try: post('invalid')
except urllib.error.HTTPError as e: assert e.code == 403
else: raise AssertionError('Token not checked')
assert post(token).status == 200
for _ in range(60):
    try:
        if 'login' in opener.open(url).geturl(): break
    except OSError: pass
    time.sleep(.5)
else: raise AssertionError('Panel login unavailable')
assert (home/'configured').exists() and not (home/'setup-token').exists()
print('Alta HTTPS, token, TOML y login del panel: OK')
