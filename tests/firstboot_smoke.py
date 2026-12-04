import os,time,ssl,urllib.request,urllib.error,json,pathlib
import tomllib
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
if os.environ.get('TEST_IMPORT'):
    data['config']=pathlib.Path('/opt/atomic-market/deploy/default.toml').read_text()
    data['config'] = data['config'].replace('[bitcoin]\n', '[bitcoin]\nuse_mempool_space_fee_estimation = true\n')
    data['config'] += '\nprice_ticker_source_htx_enabled = true\nprice_ticker_rest_url_htx = "https://retired.invalid/"\n'
else:
    data.update(daemon="http://node.test:18089", electrum="tcp://node.test:50001\nssl://node.test:50002",
                trusted="on", target="2", btc_conf="1", xmr_conf="10")
def post(tok):
    req=urllib.request.Request(url+'setup',json.dumps(data).encode(),headers={'X-Setup':tok})
    return opener.open(req)
try: post('invalid')
except urllib.error.HTTPError as e: assert e.code == 403
else: raise AssertionError('Token not checked')
assert post(token).status == 200
cfg=tomllib.loads((home/'asb/config.toml').read_text())
assert 'price_ticker_source_htx_enabled' not in cfg['maker']
assert 'price_ticker_rest_url_htx' not in cfg['maker']
if not os.environ.get('TEST_IMPORT'):
    assert cfg['monero']['daemon_url']==data['daemon'] and cfg['monero']['trusted_daemon']
    assert cfg['bitcoin']['electrum_rpc_urls']==data['electrum'].split()
    assert cfg['bitcoin']['target_block']==2 and cfg['monero']['finality_confirmations']==10
assert 'use_mempool_space_fee_estimation' not in cfg['bitcoin']
for _ in range(60):
    try:
        if 'login' in opener.open(url).geturl(): break
    except OSError: pass
    time.sleep(.5)
else: raise AssertionError('Panel login unavailable')
assert (home/'configured').exists() and not (home/'setup-token').exists()
print('Alta HTTPS, token, TOML y login del panel: OK')
