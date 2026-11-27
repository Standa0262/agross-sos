# -*- coding: utf-8 -*-
"""
Ochrana sítě prodejny (stores.chain) při POST /api/stores/sync: appka
nesmí neprázdný chain přepsat prázdným ani jiným - nikdy, bez výjimky
(síť mění jen admin přes /api/stores/update). Databáze je falešná v paměti - testy se
nikdy nepřipojují k produkčnímu Postgresu.
"""
import pytest

import backend_admin as ba
from test_change_pin import STORE_KEY

AUTH = {'Authorization': 'Bearer ' + STORE_KEY}
NET = 'Jednota spotřební družstvo v Uherském Ostrohu'
COLS = ('id', 'name', 'chain', 'manager', 'phone', 'address', 'ico', 'dic', 'email',
        'hours_week', 'hours_weekend', 'note')


class StoresDB:
    def __init__(self):
        self.stores = {}

    def connect(self):
        return self

    def cursor(self):
        return _Cur(self)

    def commit(self):
        pass

    def close(self):
        pass


class _Cur:
    def __init__(self, db):
        self.db, self.result = db, None

    def execute(self, sql, params=()):
        sql = ' '.join(sql.split())
        if sql.startswith('SELECT chain FROM stores WHERE id = %s FOR UPDATE'):
            row = self.db.stores.get(params[0])
            self.result = {'chain': row['chain']} if row else None
        elif sql.startswith('INSERT INTO stores'):
            self.db.stores[params[0]] = dict(zip(COLS, params))  # ON CONFLICT = přepis všech sloupců
        else:
            raise AssertionError(f'Neočekávaný SQL příkaz v testu: {sql}')

    def fetchone(self):
        return self.result

    def close(self):
        pass


@pytest.fixture
def db(monkeypatch):
    fake = StoresDB()
    fake.stores['jednotaostroh-013'] = dict(zip(COLS, (
        'jednotaostroh-013', 'Boršice u Blatnice 013', NET, 'M', '1', 'a', '00032310', None,
        'e', None, None, 'Typ stojanu: otočný')))
    monkeypatch.setattr(ba, 'get_db', fake.connect)
    monkeypatch.setattr(ba, 'STORE_APP_KEY', STORE_KEY)
    return fake


@pytest.fixture
def client():
    ba.app.config['TESTING'] = True
    return ba.app.test_client()


def sync(client, **body):
    body.setdefault('id', 'jednotaostroh-013')
    body.setdefault('name', 'Boršice u Blatnice 013')
    res = client.post('/api/stores/sync', json=body, headers=AUTH)
    assert res.status_code == 201
    return res


@pytest.mark.parametrize('payload', [
    {},                       # formulář "Upravit prodejnu" chain neposílá
    {'chain': ''},            # starý klient: select se vyprázdnil
    {'chain': None},
    {'chain': 'Jednota'},     # starý klient: zastaralá lokální hodnota
    {'chain': 'COOP Jednota Uherský Ostroh'},  # i "platná" jiná hodnota
    {'chain': '   '},
])
def test_neprazdny_chain_se_neprepise(client, db, payload):
    sync(client, phone='777', **payload)
    row = db.stores['jednotaostroh-013']
    assert row['chain'] == NET
    assert row['phone'] == '777'  # ostatní pole se uložila normálně


def test_nova_prodejna_dostane_chain_z_pozadavku(client, db):
    sync(client, id='123', name='Nová', chain=NET)
    assert db.stores['123']['chain'] == NET


def test_prazdny_ulozeny_chain_se_doplni(client, db):
    db.stores['jednotaostroh-013']['chain'] = ''
    sync(client, chain=NET)
    assert db.stores['jednotaostroh-013']['chain'] == NET


@pytest.mark.parametrize('existing,payload,expected', [
    (None, {}, None),
    (None, {'chain': 'X'}, 'X'),
    ('', {'chain': 'X'}, 'X'),
    ('  ', {'chain': 'X'}, 'X'),
    ('A', {'chain': 'X'}, 'A'),
    ('A', {'chain': ''}, 'A'),
    ('A', {}, 'A'),
])
def test_resolve_sync_chain(existing, payload, expected):
    assert ba.resolve_sync_chain(existing, payload) == expected
