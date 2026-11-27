# -*- coding: utf-8 -*-
"""
Formulář "Upravit prodejnu" (A_GROSS_SOS.html) nesmí poslat síť (chain) -
prohlížečový test (Pixel 7), backend podvržený přes page.route.
"""
import json

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from test_pinlogin_suggestions import base_url, browser  # noqa: E402,F401 (fixtures)

NET = 'Jednota spotřební družstvo v Uherském Ostrohu'


def _page(browser, base_url, query=''):
    ctx = browser.new_context(**browser._pw_devices['Pixel 7'], service_workers='block')
    sent = []

    def handle(route):
        if '/api/stores/sync' in route.request.url:
            sent.append(json.loads(route.request.post_data))
            return route.fulfill(status=201, content_type='application/json', body='{"success": true}')
        return route.fulfill(status=200, content_type='application/json', body='{"success": true, "stores": []}')

    ctx.route('**/agross-sos.onrender.com/**', handle)
    ctx.route('**/fonts.googleapis.com/**', lambda r: r.fulfill(status=200, body=''))
    page = ctx.new_page()
    page.goto(base_url + '/A_GROSS_SOS.html' + query)
    return page, sent


@pytest.mark.parametrize('local_chain', [NET, 'Jednota'])
def test_upravit_prodejnu_neposila_chain(browser, base_url, local_chain):
    page, sent = _page(browser, base_url, '?sit=jednotaostroh')
    page.evaluate("""c => { stores.push({id: 'jednotaostroh-013', name: 'Boršice u Blatnice 013',
                     chain: c, phone: '1'}); save(); editStore('jednotaostroh-013'); }""", local_chain)
    sel = page.locator('#f-chain')
    assert sel.evaluate('s => [s.value, s.disabled]') == [local_chain, True]  # vidět, ale zamčené
    page.locator('#f-phone').fill('777')
    page.evaluate('saveStore()')
    page.wait_for_function('() => true')
    page.wait_for_timeout(500)
    assert len(sent) == 1
    assert 'chain' not in sent[0]
    assert sent[0]['phone'] == '777'
    local = page.evaluate("stores.find(s => s.id === 'jednotaostroh-013')")
    assert local['chain'] == local_chain  # ani lokálně se nezměnila


def test_pridat_prodejnu_po_uprave_ma_odemceny_retezec_a_posle_chain(browser, base_url):
    page, sent = _page(browser, base_url)
    page.evaluate("""() => { localStorage.setItem('ag_ob', '1');
        stores.push({id: 'x', name: 'X', chain: 'Coop'}); save(); editStore('x'); closeStoreModal();
        openAddStore(); }""")
    assert page.locator('#f-chain').evaluate('s => s.disabled') is False
    page.locator('#f-name').fill('Nová prodejna')
    page.locator('#f-chain').select_option('Coop')
    page.evaluate('saveStore()')
    page.wait_for_timeout(500)
    assert sent and sent[-1]['chain'] == 'Coop'
