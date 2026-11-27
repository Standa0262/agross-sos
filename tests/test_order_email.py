# -*- coding: utf-8 -*-
"""
Testy e-mailu objednávky přes Brevo (transakční API v3).

Brevo je nahrazené lokálním HTTP serverem (FakeBrevo na 127.0.0.1) - test
jde přes skutečné urllib volání v backend_admin.send_brevo_email, ale nikdy
nekontaktuje skutečné Brevo. Databáze je falešná v paměti (FakeDB).

Spuštění:  python -m pytest tests
"""
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import backend_admin as ba  # noqa: E402

NAME = 'Ostrožanka 246'
PIN = '9711'
STORE_KEY = 'test-store-key'
ADMIN_KEY = 'test-admin-key'
MAIL_KEY = 'xkeysib-TAJNY-TESTOVACI-KLIC-0123456789'
STORE_AUTH = {'Authorization': 'Bearer ' + STORE_KEY}
ADMIN_AUTH = {'Authorization': 'Bearer ' + ADMIN_KEY}


# ── falešné Brevo ────────────────────────────────────────────────────────

class FakeBrevo:
    def __init__(self):
        self.requests = []      # [{'headers': {...}, 'body': {...}}]
        self.mode = 'ok'        # ok | unauthorized | slow | error500
        self.counter = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                fake.requests.append({'path': self.path,
                                      'headers': {k.lower(): v for k, v in self.headers.items()},
                                      'body': body})
                if fake.mode == 'slow':
                    time.sleep(1.5)
                if fake.mode == 'unauthorized':
                    self._reply(401, {'code': 'unauthorized', 'message': 'Key not found: ' + MAIL_KEY})
                elif fake.mode == 'error500':
                    self._reply(500, {'code': 'internal_error', 'message': 'boom'})
                else:
                    fake.counter += 1
                    self._reply(201, {'messageId': f'<msg-{fake.counter}@smtp-relay.mailin.fr>'})

            def _reply(self, status, data):
                raw = json.dumps(data).encode('utf-8')
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass  # klient to po timeoutu zavřel

            def log_message(self, *args):
                pass

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}/v3/smtp/email'
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


# ── falešná databáze ─────────────────────────────────────────────────────

class FakeDB:
    def __init__(self):
        self.regs = {}
        self.stores = {}
        self.orders = {}    # id -> dict sloupců
        self.altered = 0

    def connect(self):
        return FakeConn(self)


class FakeConn:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return FakeCursor(self.db)

    def commit(self):
        pass

    def close(self):
        pass


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self.result = None
        self.rows = []

    def execute(self, sql, params=()):
        sql = ' '.join(sql.split())
        db = self.db
        if sql.startswith('SELECT id FROM registrations WHERE pin = %s AND name = %s'):
            pin, name = params
            self.result = next(({'id': i} for i, r in db.regs.items()
                                if r['name'] == name and r['pin'] == pin), None)
        elif sql.startswith('SELECT * FROM stores WHERE LOWER(name) = LOWER(%s)'):
            self.result = next((dict(s) for s in db.stores.values()
                                if s['name'].lower() == params[0].lower()), None)
        elif sql.startswith('SELECT id, name, chain, address FROM stores WHERE id = %s'):
            s = db.stores.get(params[0])
            self.result = {k: s[k] for k in ('id', 'name', 'chain', 'address')} if s else None
        elif sql.startswith('ALTER TABLE orders ADD COLUMN IF NOT EXISTS email_status'):
            db.altered += 1
            self.result = None
        elif sql.startswith('INSERT INTO orders'):
            assert "'pending'" in sql
            (oid, store_id, store_name, date, items, nc, marze, moc,
             delivery, status, has_exchange) = params
            if oid in db.orders:
                self.result = None
            else:
                db.orders[oid] = {
                    'id': oid, 'store_id': store_id, 'store_name': store_name,
                    'date': datetime.fromisoformat(date.replace('Z', '+00:00')),
                    'items': items.adapted, 'nc': nc, 'marze': marze, 'moc': moc,
                    'delivery': delivery, 'status': status, 'has_exchange': has_exchange,
                    'email_status': 'pending', 'email_sent_at': None, 'email_message_id': None,
                    'created_at': None,
                }
                self.result = {'id': oid}
        elif sql.startswith('SELECT store_id FROM orders WHERE id = %s'):
            o = db.orders.get(params[0])
            self.result = {'store_id': o['store_id']} if o else None
        elif sql.startswith("UPDATE orders SET email_status = 'sending' WHERE id = %s AND email_status IN ('pending', 'failed')"):
            o = db.orders.get(params[0])
            if o and o['email_status'] in ('pending', 'failed'):
                o['email_status'] = 'sending'
                self.result = dict(o)
            else:
                self.result = None
        elif sql.startswith("UPDATE orders SET email_status = 'sending' WHERE id = %s AND (email_status IS NULL OR email_status <> 'sent')"):
            o = db.orders.get(params[0])
            if o and o['email_status'] != 'sent':
                o['email_status'] = 'sending'
                self.result = dict(o)
            else:
                self.result = None
        elif sql.startswith('SELECT email_status FROM orders WHERE id = %s'):
            o = db.orders.get(params[0])
            self.result = {'email_status': o['email_status']} if o else None
        elif sql.startswith("UPDATE orders SET email_status = 'sent', email_sent_at = NOW(), email_message_id = %s WHERE id = %s"):
            mid, oid = params
            db.orders[oid].update(email_status='sent', email_sent_at=datetime.now(timezone.utc),
                                  email_message_id=mid)
        elif sql.startswith("UPDATE orders SET email_status = 'failed' WHERE id = %s"):
            db.orders[params[0]]['email_status'] = 'failed'
        elif sql.startswith('SELECT * FROM orders ORDER BY date DESC'):
            self.rows = [dict(o) for o in db.orders.values()]
        else:
            raise AssertionError(f'Neočekávaný SQL příkaz v testu: {sql}')

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.rows

    def close(self):
        pass


# ── fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture
def brevo():
    fake = FakeBrevo()
    yield fake
    fake.stop()


@pytest.fixture
def db(monkeypatch, brevo):
    fake = FakeDB()
    fake.regs[50] = {'name': NAME, 'pin': PIN}
    fake.stores['658'] = {
        'id': '658', 'name': NAME, 'chain': 'Jednota spotřební družstvo v Uherském Ostrohu',
        'address': 'Ostrožská Nová Ves 246', 'manager': 'Jana Vedoucí',
        'phone': '+420 777 123 456', 'email': 'prodejna@example.cz',
    }
    monkeypatch.setattr(ba, 'get_db', fake.connect)
    monkeypatch.setattr(ba, 'STORE_APP_KEY', STORE_KEY)
    monkeypatch.setattr(ba, 'ADMIN_API_KEY', ADMIN_KEY)
    monkeypatch.setattr(ba, 'BREVO_SEND_URL', brevo.url)
    monkeypatch.setattr(ba, 'MAIL_TIMEOUT_SECONDS', 0.5)
    monkeypatch.setattr(ba, '_email_columns_ready', False)
    monkeypatch.setenv('MAIL_API_KEY', MAIL_KEY)
    monkeypatch.setenv('MAIL_FROM', 'sos@mail.a-gross.eu')
    monkeypatch.setenv('MAIL_FROM_NAME', 'A-GROSS SOS')
    monkeypatch.setenv('MAIL_REPLY_TO', 'litvin@a-gross.cz')
    monkeypatch.setenv('ORDER_MAIL_TO', 'objednavky@a-gross.cz, litvin@a-gross.cz')
    ba._rate_limit_attempts.clear()
    ba._name_failed_attempts.clear()
    return fake


@pytest.fixture
def client():
    ba.app.config['TESTING'] = True
    return ba.app.test_client()


@pytest.fixture(autouse=True)
def klic_nikdy_v_logu(capsys, caplog):
    """Po KAŽDÉM testu: API klíč Brevo není v ničem, co šlo do logu."""
    yield
    out = capsys.readouterr()
    assert MAIL_KEY not in out.out + out.err
    assert MAIL_KEY not in caplog.text


def order_body(order_id=1795770101075, items=None, **extra):
    return {
        'name': NAME, 'pin': PIN, 'id': order_id, 'storeId': 'klient-id', 'storeName': 'cokoli',
        'date': '2026-11-27T09:03:00.000Z', 'delivery': 'Ihned / do 24 hodin', 'hasExchange': False,
        'items': items or [
            {'kod': 'S276921', 'nazev': 'JEHLY ORGAN UNIVERSAL 10ks', 'qty': 13, 'nc': 0.01},
            {'kod': 'S80415', 'nazev': 'JEHLY ORGAN Super Stretch 75, 5ks', 'qty': 5},
        ],
        **extra,
    }


def send(client, body):
    return client.post('/api/orders/sync', json=body, headers=STORE_AUTH)


# ── odeslání objednávky ──────────────────────────────────────────────────

def test_objednavka_posle_jeden_email_oběma_prijemcum(client, db, brevo):
    res = send(client, order_body())
    assert res.status_code == 201
    data = res.get_json()
    assert data['email_sent'] is True and data['duplicate'] is False
    assert len(brevo.requests) == 1
    req = brevo.requests[0]
    assert req['path'] == '/v3/smtp/email'
    assert req['headers']['api-key'] == MAIL_KEY
    body = req['body']
    assert body['sender'] == {'name': 'A-GROSS SOS', 'email': 'sos@mail.a-gross.eu'}
    assert body['to'] == [{'email': 'objednavky@a-gross.cz'}, {'email': 'litvin@a-gross.cz'}]
    assert body['replyTo'] == {'email': 'litvin@a-gross.cz'}
    assert body['subject'] == ('Objednávka č. 1795770101075 – '
                               'Jednota spotřební družstvo v Uherském Ostrohu – Ostrožanka 246')
    o = db.orders['1795770101075']
    assert o['email_status'] == 'sent'
    assert o['email_message_id'] == '<msg-1@smtp-relay.mailin.fr>'
    assert db.altered == 1


def test_email_ma_serverove_ceny_tabulku_a_zadne_osobni_udaje(client, db, brevo):
    send(client, order_body())
    body = brevo.requests[0]['body']
    h, t = body['htmlContent'], body['textContent']
    # celofán (Jednota Ostroh): 13 × 37,44 = 486,72 ; 5 × 33,78 = 168,90
    for part in ('S276921', 'JEHLY ORGAN UNIVERSAL 10ks', '37,44', '486,72', '168,90',
                 '655,62', '1 681,20', '61,0 %', 'Ihned / do 24 hodin',
                 'Ostrožská Nová Ves 246', 'celofán', '27. 11. 2026 10:03'):
        assert part in h, part
    assert '<table' in h and h.count('<tr>') == 4  # hlavička + 2 položky + součet
    assert '13 ks × 37,44 Kč = 486,72 Kč' in t
    assert '0,01' not in h  # cena od klienta se ignoruje
    for pii in ('Jana Vedoucí', '777 123 456', 'prodejna@example.cz', PIN):
        assert pii not in h and pii not in t and pii not in body['subject']


def test_nazev_polozky_od_klienta_je_v_html_escapovany(client, db, brevo):
    items = [{'kod': 'S276921', 'nazev': '<script>alert(1)</script><b>x</b>', 'qty': 1}]
    send(client, order_body(items=items))
    h = brevo.requests[0]['body']['htmlContent']
    assert '<script>' not in h and '<b>x</b>' not in h
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in h


def test_opakovane_odeslani_neposle_druhy_email(client, db, brevo):
    first = send(client, order_body())
    assert first.get_json()['email_sent'] is True
    for _ in range(3):
        res = send(client, order_body())
        assert res.status_code == 201
        data = res.get_json()
        assert data['duplicate'] is True and data['email_sent'] is True
    assert len(brevo.requests) == 1


def test_brevo_401_email_failed_klic_neni_v_logu_ani_odpovedi(client, db, brevo, capsys):
    brevo.mode = 'unauthorized'
    res = send(client, order_body())
    assert res.status_code == 201  # objednávka je uložená i bez e-mailu
    data = res.get_json()
    assert data['email_sent'] is False and data['success'] is True
    assert MAIL_KEY not in res.get_data(as_text=True)
    assert db.orders['1795770101075']['email_status'] == 'failed'
    log = capsys.readouterr().out
    assert 'E-mail objednávky 1795770101075 selhal: HTTP 401 unauthorized' in log
    assert 'Key not found' not in log  # text odpovědi Brevo se neloguje
    # Opakované odeslání z appky po selhání e-mail zkusí znovu - jednou.
    brevo.mode = 'ok'
    res = send(client, order_body())
    assert res.get_json()['email_sent'] is True
    res = send(client, order_body())
    assert res.get_json()['email_sent'] is True
    assert len(brevo.requests) == 2  # 1× 401 + 1× úspěch
    assert db.orders['1795770101075']['email_status'] == 'sent'


def test_brevo_timeout_objednavka_ulozena_email_failed(client, db, brevo, capsys):
    brevo.mode = 'slow'
    t0 = time.time()
    res = send(client, order_body())
    assert time.time() - t0 < 1.4  # nečeká na Brevo déle než timeout (0,5 s)
    assert res.status_code == 201 and res.get_json()['email_sent'] is False
    assert db.orders['1795770101075']['email_status'] == 'failed'
    assert 'selhal: timeout' in capsys.readouterr().out


def test_brevo_500_email_failed(client, db, brevo, capsys):
    brevo.mode = 'error500'
    res = send(client, order_body())
    assert res.get_json()['email_sent'] is False
    assert db.orders['1795770101075']['email_status'] == 'failed'
    assert 'HTTP 500 internal_error' in capsys.readouterr().out


def test_bez_mail_api_key_objednavka_projde_email_ceka(client, db, brevo, monkeypatch, capsys):
    monkeypatch.delenv('MAIL_API_KEY')
    res = send(client, order_body())
    assert res.status_code == 201 and res.get_json()['email_sent'] is False
    assert brevo.requests == []
    assert db.orders['1795770101075']['email_status'] == 'pending'
    assert 'není nastaveno MAIL_API_KEY' in capsys.readouterr().out


def test_rozpracovany_email_jiny_pozadavek_neposle_znovu(client, db, brevo):
    send(client, order_body())
    db.orders['1795770101075']['email_status'] = 'sending'  # jako souběžný požadavek
    res = send(client, order_body())
    assert res.get_json()['email_sent'] is False
    assert len(brevo.requests) == 1


def test_chyba_db_pri_emailu_neshodi_objednavku(client, db, brevo, monkeypatch):
    def boom(order_id, admin_resend=False):
        raise RuntimeError('db down')
    monkeypatch.setattr(ba, 'deliver_order_email', boom)
    res = send(client, order_body())
    assert res.status_code == 201
    assert res.get_json()['email_sent'] is False


# ── admin ────────────────────────────────────────────────────────────────

def test_admin_resend_vyzaduje_admin_klic(client, db, brevo):
    send(client, order_body())
    assert client.post('/api/orders/1795770101075/resend-email').status_code == 401
    assert client.post('/api/orders/1795770101075/resend-email', headers=STORE_AUTH).status_code == 401


def test_admin_resend_po_selhani_posle_jednou(client, db, brevo):
    brevo.mode = 'unauthorized'
    send(client, order_body())
    brevo.mode = 'ok'
    res = client.post('/api/orders/1795770101075/resend-email', headers=ADMIN_AUTH)
    assert res.status_code == 200
    assert res.get_json()['email_sent'] is True and res.get_json()['alreadySent'] is False
    res = client.post('/api/orders/1795770101075/resend-email', headers=ADMIN_AUTH)
    assert res.get_json()['email_sent'] is True and res.get_json()['alreadySent'] is True
    assert len(brevo.requests) == 2
    assert db.orders['1795770101075']['email_status'] == 'sent'


def test_admin_resend_zaseknuty_sending(client, db, brevo):
    send(client, order_body())
    o = db.orders['1795770101075']
    o['email_status'] = 'sending'
    res = client.post('/api/orders/1795770101075/resend-email', headers=ADMIN_AUTH)
    assert res.get_json()['email_sent'] is True
    assert len(brevo.requests) == 2


def test_admin_resend_neexistujici_objednavka_404(client, db, brevo):
    res = client.post('/api/orders/123/resend-email', headers=ADMIN_AUTH)
    assert res.status_code == 404
    assert brevo.requests == []


def test_admin_test_email(client, db, brevo):
    assert client.post('/api/admin/test-email').status_code == 401
    assert client.post('/api/admin/test-email', headers=STORE_AUTH).status_code == 401
    res = client.post('/api/admin/test-email', headers=ADMIN_AUTH)
    assert res.status_code == 200
    data = res.get_json()
    assert data == {'email_sent': True, 'messageId': '<msg-1@smtp-relay.mailin.fr>', 'result': 'sent'}
    body = brevo.requests[0]['body']
    assert body['subject'].startswith('[TEST] Objednávka č. TEST-')
    assert 'ZKUŠEBNÍ E-MAIL' in body['htmlContent'] and 'ZKUŠEBNÍ E-MAIL' in body['textContent']
    assert len(body['to']) == 2
    assert db.orders == {}  # nic se neuložilo


def test_admin_test_email_selhani_vrati_jen_kod(client, db, brevo):
    brevo.mode = 'unauthorized'
    res = client.post('/api/admin/test-email', headers=ADMIN_AUTH)
    assert res.get_json() == {'email_sent': False, 'messageId': None, 'result': 'http_401_unauthorized'}
    assert MAIL_KEY not in res.get_data(as_text=True)


def test_admin_seznam_objednavek_obsahuje_stav_emailu(client, db, brevo):
    brevo.mode = 'unauthorized'
    send(client, order_body())
    res = client.get('/api/orders', headers=ADMIN_AUTH)
    o = res.get_json()['orders'][0]
    assert o['emailStatus'] == 'failed' and o['emailSentAt'] is None
    brevo.mode = 'ok'
    send(client, order_body(order_id=1795770101076))
    res = client.get('/api/orders', headers=ADMIN_AUTH)
    by_id = {o['id']: o for o in res.get_json()['orders']}
    assert by_id['1795770101076']['emailStatus'] == 'sent'
    assert by_id['1795770101076']['emailSentAt'].startswith('20')


def test_build_order_email_bez_prodejny_v_db():
    subject, h, t = ba.build_order_email({
        'id': '1', 'store_id': 'x', 'store_name': 'Koloniál\r\nBcc: x@y.cz', 'date': None,
        'items': [{'kod': 'S199', 'nazev': 'Tkaničky', 'qty': 2, 'nc': 10.4, 'moc': 25.9}],
        'nc': 20.8, 'marze': 31.0, 'moc': 51.8, 'delivery': None, 'has_exchange': True,
    }, None)
    assert '\r' not in subject and '\n' not in subject
    assert 'Výměna ležáků: ano' in t and 'krabička' in t


def test_cas_v_emailu_je_prazsky_zimni_i_letni():
    assert ba._format_order_date('2026-11-27T09:03:00Z') == '27. 11. 2026 10:03'
    assert ba._format_order_date('2026-07-01T09:03:00Z') == '1. 7. 2026 11:03'
    assert ba._format_order_date('2026-03-29T00:59:00Z') == '29. 3. 2026 01:59'
    assert ba._format_order_date('2026-03-29T01:00:00Z') == '29. 3. 2026 03:00'
    assert ba._format_order_date(datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc)) == '25. 10. 2026 02:30'
