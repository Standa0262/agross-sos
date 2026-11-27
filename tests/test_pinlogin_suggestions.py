# -*- coding: utf-8 -*-
"""
Našeptávač "Název prodejny" v přihlášení PINem (A_GROSS_SOS.html) -
prohlížečové testy přes Playwright (mobil Pixel 7, tapy, prázdné úložiště).

Appka se servíruje lokálně a VŠECHNY požadavky na backend (onrender.com)
jsou podvržené přes page.route - testy nikdy nesahají na ostrý server.
Bez nainstalovaného Playwrightu (pip install playwright && playwright
install chromium) se přeskočí.
"""
import functools
import http.server
import json
import pathlib
import threading

import pytest

sync_api = pytest.importorskip('playwright.sync_api')

ROOT = pathlib.Path(__file__).resolve().parent.parent
NET_CHAIN = 'Jednota spotřební družstvo v Uherském Ostrohu'

# 40 prodejen sítě (jména jako v ostrých datech: obec + číslo pobočky),
# z toho jen 2 obsahují "ostro", plus prodejny jiných sítí.
TOWNS = ['Opatovice', 'Radslavice', 'Polkovice', 'Uhřičice', 'Dolní Újezd', 'Oplocany',
         'Lazníky', 'Prosenice', 'Bělotín', 'Domaželice', 'Jalubí', 'Hluk',
         'Starý Hrozenkov', 'Pašovice', 'Zlechov', 'Březolupy', 'Záhorovice', 'Ořechov',
         'Tupesy', 'Traplice', 'Spytihněv', 'Huštěnovice', 'Polešovice', 'Dolní Němčí',
         'Vlčnov', 'Šumice', 'Boršice', 'Knězpole', 'Horní Němčí', 'Prakšice',
         'Nezdenice', 'Nedachlebice', 'Mistřice', 'Kudlovice', 'Kunovice', 'Částkov',
         'Strání – Květná', 'Boršice u Blatnice']
NET_STORES = ([{'id': f'n{i}', 'name': f'{t} {100 + i:03d}', 'chain': NET_CHAIN}
               for i, t in enumerate(TOWNS)]
              + [{'id': 'n-ostroh', 'name': 'Uh. Ostroh 135', 'chain': NET_CHAIN},
                 {'id': 'n-ostr', 'name': 'Uherský Ostroh – Ostrožanka 246', 'chain': NET_CHAIN}])
OTHER_STORES = [{'id': f'o{i}', 'name': f'Cizí prodejna {i}', 'chain': 'Obchodní aliance JAVOR'}
                for i in range(6)] + [{'id': 'o-null', 'name': 'Bez sítě', 'chain': None}]
ALL_STORES = [dict(s, lat=None, lon=None, city=None) for s in NET_STORES + OTHER_STORES]
assert len(NET_STORES) == 40


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture(scope='module')
def base_url():
    handler = functools.partial(_QuietHandler, directory=str(ROOT))
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_address[1]}'
    srv.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        b._pw_devices = p.devices
        yield b
        b.close()


def _open(browser, url, stores_delay=0.0, stores_fail=False):
    """Nový kontext = prázdné úložiště; vrací (page, stav backendu)."""
    ctx = browser.new_context(**browser._pw_devices['Pixel 7'], service_workers='block')
    state = {'fail': stores_fail, 'calls': 0}

    def handle(route):
        u = route.request.url
        if '/api/stores/public' in u:
            state['calls'] += 1
            if state['fail']:
                return route.fulfill(status=503, body='<html>Service Unavailable</html>',
                                     content_type='text/html')
            return route.fulfill(status=200, content_type='application/json',
                                 body=json.dumps({'success': True, 'count': len(ALL_STORES),
                                                  'stores': ALL_STORES}))
        if route.request.method == 'POST':
            return route.fulfill(status=500, body='{}', content_type='application/json')
        return route.fulfill(status=200, content_type='application/json', body='{"success": true}')

    ctx.route('**/agross-sos.onrender.com/**', handle)
    ctx.route('**/fonts.googleapis.com/**', lambda r: r.fulfill(status=200, body=''))
    if stores_delay:
        # "Spící" server: odpověď na /api/stores/public přijde až po
        # stores_delay s (zpoždění v prohlížeči - sleep v route handleru
        # by zablokoval celý Playwright).
        ctx.add_init_script('''(() => {
          const orig = window.fetch.bind(window);
          window.fetch = (u, o) => String(u).includes('/api/stores/public')
            ? new Promise(r => setTimeout(r, %d)).then(() => orig(u, o))
            : orig(u, o);
        })();''' % int(stores_delay * 1000))
    page = ctx.new_page()
    page.goto(url)
    return page, state


def _items(page):
    return page.locator('#pinlogin-suggestions .form-suggestion-item').all_inner_texts()


def _open_pin_login(page):
    page.get_by_text('Už mám PIN').first.tap()
    page.locator('#pinLoginModal.open').wait_for()


def test_sit_cely_seznam_po_tapnuti_abecedne_a_scrollovatelny(browser, base_url):
    page, _ = _open(browser, base_url + '/A_GROSS_SOS.html?sit=jednotaostroh')
    _open_pin_login(page)
    page.locator('#pinlogin-name').tap()  # nic nepsat
    page.wait_for_function("document.querySelectorAll('#pinlogin-suggestions .form-suggestion-item').length > 1")
    items = _items(page)
    assert len(items) == 40
    assert set(items) == {s['name'] for s in NET_STORES}  # žádná cizí síť
    # abecedně podle češtiny (stejně jako appka: localeCompare 'cs')
    cs_sorted = page.evaluate("a => a.slice().sort((x, y) => x.localeCompare(y, 'cs'))", items)
    assert items == cs_sorted
    box = page.locator('#pinlogin-suggestions')
    dims = box.evaluate('b => ({sh: b.scrollHeight, ch: b.clientHeight, oy: getComputedStyle(b).overflowY})')
    assert dims['oy'] == 'auto' and dims['sh'] > dims['ch']
    # poslední položka je dosažitelná scrollem a jde vybrat tapem
    last = page.locator('#pinlogin-suggestions .form-suggestion-item').last
    last.scroll_into_view_if_needed()
    last_name = last.inner_text()
    last.tap()
    assert page.locator('#pinlogin-name').input_value() == last_name
    assert not box.evaluate("b => b.classList.contains('open')")


def test_sit_psani_filtruje(browser, base_url):
    page, _ = _open(browser, base_url + '/A_GROSS_SOS.html?sit=jednotaostroh')
    _open_pin_login(page)
    inp = page.locator('#pinlogin-name')
    inp.tap()
    page.wait_for_function("document.querySelectorAll('#pinlogin-suggestions .form-suggestion-item').length > 1")
    inp.type('ostro', delay=30)
    assert _items(page) == ['Uh. Ostroh 135', 'Uherský Ostroh – Ostrožanka 246']
    inp.fill('')
    inp.type('borsice', delay=30)  # bez diakritiky
    assert _items(page) == ['Boršice 126', 'Boršice u Blatnice 137']


def test_sit_spici_server_hlaska_a_pak_seznam_bez_psani(browser, base_url):
    page, _ = _open(browser, base_url + '/A_GROSS_SOS.html?sit=jednotaostroh', stores_delay=4)
    _open_pin_login(page)
    page.locator('#pinlogin-name').tap()
    hint = page.locator('#pinlogin-suggestions')
    sync_api.expect(hint).to_contain_text('Načítám seznam prodejen…', timeout=2000)
    sync_api.expect(page.locator('#pinlogin-suggestions .form-suggestion-item')).to_have_count(40, timeout=15000)


def test_sit_chyba_serveru_zkusit_znovu(browser, base_url):
    page, state = _open(browser, base_url + '/A_GROSS_SOS.html?sit=jednotaostroh', stores_fail=True)
    _open_pin_login(page)
    page.locator('#pinlogin-name').tap()
    retry = page.locator('#pinlogin-suggestions .retry-btn')
    sync_api.expect(retry).to_have_text('Zkusit znovu', timeout=10000)
    state['fail'] = False
    retry.tap()
    sync_api.expect(page.locator('#pinlogin-suggestions .form-suggestion-item')).to_have_count(40, timeout=10000)


def test_bez_site_zustava_8_navrhu(browser, base_url):
    page, _ = _open(browser, base_url + '/A_GROSS_SOS.html')
    page.evaluate('openPinLoginModal()')  # bez ?sit= je přes appku onboarding
    page.wait_for_function("_pinLoginStoresState === 'ok'")
    page.evaluate("document.getElementById('pinlogin-name').click()")
    page.wait_for_function("document.querySelectorAll('#pinlogin-suggestions .form-suggestion-item').length > 0")
    assert len(_items(page)) == 8
