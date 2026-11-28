#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A-GROSS SOS – Admin Backend
Měsíční reporting pro sítě a správa komisí

Instalace:
    pip install flask flask-cors psycopg2-binary python-dateutil

Spuštění:
    DATABASE_URL=postgresql://... ADMIN_API_KEY=... STORE_APP_KEY=... python backend_admin.py

Autentizace (hlavička Authorization: Bearer <klíč>):
    ADMIN_API_KEY – admin panel (GET /api/orders, GET /api/stores, reporty, mazání, notifikace)
    STORE_APP_KEY – appka prodejen (orders/sync, stores/sync, check-exclusivity)
    bez klíče     – /health, /api/health, /api/catalogs/sync, /api/stores/public,
                    /api/notifications/active

API Endpoints:
    POST /api/db/init – Vytvoří databázové tabulky (pokud neexistují) [admin]
    POST /api/orders/sync – Příjem offline objednávek (ukládá do DB, pošle
        e-mail přes Brevo, v odpovědi email_sent true/false) [store]
    POST /api/orders/<id>/resend-email – Znovu poslat e-mail objednávky [admin]
    POST /api/admin/test-email – Zkušební e-mail na ORDER_MAIL_TO [admin]
    GET /api/orders – Objednávky (filtr store_id, from_date, to_date, network) [admin]
    POST /api/stores/sync – Uložení/aktualizace prodejny [store]
    GET /api/stores – Všechny prodejny, včetně PII [admin]
    GET /api/stores/public – Prodejny bez PII (jméno/řetězec/GPS/město) [public]
    GET /api/reports/monthly – Měsíční report pro síť [admin]
    POST /api/registrations/verify – Ověření jméno+PIN, rate limited [public]
    POST /api/catalog/prices – NC ceny katalogu pro přihlášenou prodejnu
        (jméno+PIN, stejné ověření a rate limit jako verify) [public]
    POST /api/registrations/change-pin – Změna PINu prodejnou (jméno+PIN+nový
        PIN, stejné ověření a rate limit jako verify) [public]
"""

from flask import Flask, request, jsonify, has_request_context
from flask_cors import CORS
import json
import os
import re
import sys
import traceback
import hmac
import html
import socket
import time
import urllib.error
import urllib.request
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from functools import wraps
from datetime import datetime, timedelta, timezone
from collections import defaultdict
import psycopg2
from psycopg2.extras import RealDictCursor, Json

app = Flask(__name__)

ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get(
        'ALLOWED_ORIGINS', 'https://standa0262.github.io,null'
    ).split(',') if o.strip()
]
CORS(app, origins=ALLOWED_ORIGINS)

# ═════════════════════════════════════════════════════════════════════
# KONFIGURACE
# ═════════════════════════════════════════════════════════════════════

COMMISSION_RATES = {
    'Provector': 0.05,  # 5%
    'MO Partner': 0.05, # 5%
    # Přidat další sítě dle dohody
}

# ═════════════════════════════════════════════════════════════════════
# AUTORITATIVNÍ CENÍK (server-side zdroj pravdy pro ceny)
# ═════════════════════════════════════════════════════════════════════
# MUSÍ SE RUČNĚ SYNCHRONIZOVAT S PRODUCTS V A_GROSS_SOS.html PŘI KAŽDÉ
# ZMĚNĚ CENÍKU! Klient (appka prodejen) posílá jen kód a množství - nc/moc
# se VŽDY dopočítávají odsud, hodnoty poslané klientem se ignorují (viz
# recompute_order_pricing / endpoint /api/catalog/prices).
#
# ncCelofan: None = produkt v celofánovém balení není, použije se ncKrabicka
# i pro sítě s packaging:'celofan'.
PRICE_TABLE = {
    'S276921':   {'ncKrabicka': 39.44, 'ncCelofan': 37.44, 'moc': 95.9},
    'S276922':   {'ncKrabicka': 31.03, 'ncCelofan': 29.03, 'moc': 74.9},
    'S80415':    {'ncKrabicka': 35.78, 'ncCelofan': 33.78, 'moc': 86.9},
    'S80398':    {'ncKrabicka': 22.9,  'ncCelofan': 26.40, 'moc': 51.9},
    'S660085':   {'ncKrabicka': 28.49, 'ncCelofan': 26.49, 'moc': 69.90},
    'S80412':    {'ncKrabicka': 23.32, 'ncCelofan': 21.32, 'moc': 56.9},
    'S235':      {'ncKrabicka': 21.63, 'ncCelofan': 19.63, 'moc': 54.9},
    'S199':      {'ncKrabicka': 10.4,  'ncCelofan': 8.40,  'moc': 25.9},
    'S830040':   {'ncKrabicka': 27.48, 'ncCelofan': 25.48, 'moc': 59.90},
    'S830462':   {'ncKrabicka': 32.5,  'ncCelofan': 30.50, 'moc': 78.9},
    'S830095':   {'ncKrabicka': 32.5,  'ncCelofan': 30.50, 'moc': 78.9},
    'S700808':   {'ncKrabicka': 14.4,  'ncCelofan': 12.40, 'moc': 34.9},
    'S224004-1': {'ncKrabicka': 18.76, 'ncCelofan': 16.76, 'moc': 45.9},
    'S224004':   {'ncKrabicka': 18.76, 'ncCelofan': 16.76, 'moc': 45.9},
    'S224004-3': {'ncKrabicka': 18.76, 'ncCelofan': 16.76, 'moc': 45.90},
    'S314':      {'ncKrabicka': 28.18, 'ncCelofan': 26.18, 'moc': 68.90},
    'S661620':   {'ncKrabicka': 31.06, 'ncCelofan': 29.06, 'moc': 74.9},
    'S76':       {'ncKrabicka': 13.86, 'ncCelofan': 11.86, 'moc': 33.9},
    'S100':      {'ncKrabicka': 18.34, 'ncCelofan': 16.34, 'moc': 44.9},
    'S1020':     {'ncKrabicka': 10.4,  'ncCelofan': 11.90, 'moc': 25.90},
    'S1075':     {'ncKrabicka': 18.96, 'ncCelofan': 16.96, 'moc': 45.9},
    'S5080':     {'ncKrabicka': 19.8,  'ncCelofan': 17.80, 'moc': 47.9},
    'S342-1':    {'ncKrabicka': 12.9,  'ncCelofan': None,  'moc': 31.90},
    'S342-2':    {'ncKrabicka': 12.9,  'ncCelofan': None,  'moc': 31.90},
    'S304-1':    {'ncKrabicka': 13.9,  'ncCelofan': None,  'moc': 33.90},
    'S304-2':    {'ncKrabicka': 13.9,  'ncCelofan': None,  'moc': 33.90},
    'S668-1':    {'ncKrabicka': 14.9,  'ncCelofan': None,  'moc': 36.90},
    'S668-2':    {'ncKrabicka': 14.9,  'ncCelofan': None,  'moc': 36.90},
    'S559':      {'ncKrabicka': 7.05,  'ncCelofan': None,  'moc': 17.90},
    'S344-1':    {'ncKrabicka': 19.6,  'ncCelofan': 23.10, 'moc': 47.9},
    'S344-2':    {'ncKrabicka': 19.6,  'ncCelofan': 23.10, 'moc': 47.9},
    'S344-3':    {'ncKrabicka': 19.6,  'ncCelofan': 23.10, 'moc': 47.9},
    'S9901':     {'ncKrabicka': 16.4,  'ncCelofan': 14.40, 'moc': 39.9},
    'S9902':     {'ncKrabicka': 17.5,  'ncCelofan': 15.50, 'moc': 42.9},
    'S9903':     {'ncKrabicka': 16.4,  'ncCelofan': 14.40, 'moc': 39.9},
    'S9904':     {'ncKrabicka': 17.5,  'ncCelofan': 15.50, 'moc': 42.9},
    'S9905':     {'ncKrabicka': 17.4,  'ncCelofan': 15.40, 'moc': 42.90},
    'S9906':     {'ncKrabicka': 18.5,  'ncCelofan': 16.50, 'moc': 44.9},
    'S80394':    {'ncKrabicka': 17.67, 'ncCelofan': 21.17, 'moc': 42.9},
    'S80399':    {'ncKrabicka': 22.08, 'ncCelofan': 25.58, 'moc': 53.9},
    'S80400':    {'ncKrabicka': 19.58, 'ncCelofan': 23.08, 'moc': 47.9},
}

# MUSÍ SE RUČNĚ SYNCHRONIZOVAT S NETWORKS V A_GROSS_SOS.html PŘI KAŽDÉ
# ZMĚNĚ! Zrcadlí jen pole packaging (typ balení určuje, jestli se použije
# ncKrabicka nebo ncCelofan). key = klíč sítě, name/shortName = stejnojmenná
# pole NETWORKS[key] - používají se k dohledání sítě podle textového pole
# stores.chain (viz get_packaging_for_chain).
#
# DŮLEŽITÉ: appka při registraci pod síťovým odkazem (?sit=...) ukládá do
# stores.chain rovnou celé NETWORKS[key].name (window._lockedChain = net.name
# v A_GROSS_SOS.html), ne shortName - proto se matchuje primárně na name.
NETWORKS_PACKAGING = {
    'javor':         {'name': 'Obchodní aliance JAVOR',        'shortName': 'JAVOR',          'packaging': None},
    'mopartner':     {'name': 'MO Partner',                    'shortName': 'MO PARTNER',     'packaging': None},
    'bala':          {'name': 'BALA',                          'shortName': 'BALA',           'packaging': None},
    'coophb':        {'name': 'COOP Havlíčkův Brod',           'shortName': 'COOP HB',        'packaging': 'celofan'},
    'jednotaostroh': {'name': 'COOP Jednota Uherský Ostroh',   'shortName': 'JEDNOTA OSTROH', 'packaging': 'celofan'},
    # Oficiální název družstva (stores.chain u 40 bulk importovaných prodejen
    # byl opraven z "COOP Jednota Uherský Ostroh" na tenhle přesný název) -
    # starý klíč výše NEODSTRAŇOVAT, jde o stejnou síť/packaging, jen jiný
    # textový chain match.
    'jednotaostroh2': {'name': 'Jednota spotřební družstvo v Uherském Ostrohu', 'shortName': 'JEDNOTA OSTROH', 'packaging': 'celofan'},
}


def get_packaging_for_chain(chain):
    """
    Dohledá typ balení (celofán/krabička) podle textového pole stores.chain
    (resp. u registrací obdobného zdroje). Zkouší postupně: klíč sítě, přesnou
    shodu s name (to appka reálně ukládá u síťově uzamčených prodejen), a jako
    fallback podřetězec shortName (pro ručně vyplněný chain). Když se síť
    nedá určit, výchozí je krabička (None) - stejné chování jako appka bez
    ?sit= parametru.
    """
    if not chain:
        return None
    chain_lower = chain.strip().lower()
    for key, cfg in NETWORKS_PACKAGING.items():
        if chain_lower == key.lower() or chain_lower == cfg['name'].lower():
            return cfg['packaging']
    for key, cfg in NETWORKS_PACKAGING.items():
        if cfg['shortName'].lower() in chain_lower:
            return cfg['packaging']
    return None


def recompute_order_pricing(items, packaging):
    """
    Autoritativní přepočet nc/marze/moc z PRICE_TABLE - hodnoty poslané
    klientem se IGNORUJÍ (appka je posílá jen pro čitelnost JSONu, ne jako
    zdroj pravdy). Vrací (přepočtené položky, nc, marze, moc).
    Raises ValueError(kod) když položka odkazuje na neexistující kód.
    """
    total_nc = 0.0
    total_moc = 0.0
    recomputed = []
    for it in (items or []):
        kod = str(it.get('kod', '')).strip()
        price = PRICE_TABLE.get(kod)
        if not price:
            raise ValueError(kod)
        try:
            qty = float(it.get('qty', 0) or 0)
        except (TypeError, ValueError):
            qty = 0
        unit_nc = price['ncCelofan'] if (packaging == 'celofan' and price['ncCelofan'] is not None) else price['ncKrabicka']
        unit_moc = price['moc']
        total_nc += unit_nc * qty
        total_moc += unit_moc * qty
        recomputed.append({**it, 'nc': unit_nc, 'moc': unit_moc})
    return recomputed, round(total_nc, 2), round(total_moc - total_nc, 2), round(total_moc, 2)

# ═════════════════════════════════════════════════════════════════════
# AUTENTIZACE (Bearer token v hlavičce Authorization)
# ═════════════════════════════════════════════════════════════════════
# ADMIN_API_KEY – admin panel (AGROSS_SOS_ADMIN.html), zadává se ručně
#                 do prohlížeče, NIKDY není součástí zdrojáku ani gitu.
# STORE_APP_KEY – appka pro prodejny (A_GROSS_SOS.html / _VI.html), je
#                 natvrdo v klientském JS – nejde o skutečné tajemství,
#                 jen o clonu proti masovému/náhodnému scanování.
# Obě se nastavují VÝHRADNĚ jako env proměnné (Render → Settings → Environment).

ADMIN_API_KEY = os.environ.get('ADMIN_API_KEY')
STORE_APP_KEY = os.environ.get('STORE_APP_KEY')


def _key_matches(expected):
    if not expected:
        return False
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return False
    return hmac.compare_digest(auth[7:], expected)


def require_admin_key(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not _key_matches(ADMIN_API_KEY):
            return jsonify({'error': 'Unauthorized'}), 401
        return f(*args, **kwargs)
    return wrapper


def require_store_key(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not _key_matches(STORE_APP_KEY):
            return jsonify({'error': 'Unauthorized'}), 401
        return f(*args, **kwargs)
    return wrapper

# ═════════════════════════════════════════════════════════════════════
# RATE LIMITING (ochrana ověřování jméno+PIN proti brute-force)
# ═════════════════════════════════════════════════════════════════════
# Jednoduchý in-memory limiter klíčovaný podle (name, IP) - pro tuhle appku
# (jeden Render web dyno, malý provoz) dostatečné. POZOR: stav se ztrácí při
# restartu procesu a nesdílí se mezi více workery/instancemi - pokud by appka
# časem běžela na více instancích, je potřeba přejít na sdílené úložiště
# (Redis, nebo tabulka v Postgresu).
#
# Sdílí ji /api/registrations/verify, /api/catalog/prices, /api/orders/sync
# i /api/registrations/change-pin - všechny ověřují stejnou dvojici name+pin,
# takže mají sdílet i limit pokusů. Počítají se jen NEÚSPĚŠNÉ pokusy (špatný
# PIN, viz record_failed_attempt) - dřív se počítal každý požadavek, takže
# přihlášení + pár otevření appky + objednávka za 5 minut skončily 429
# a objednávka se na server vůbec neuložila.
_rate_limit_attempts = defaultdict(list)  # (name, ip) -> [timestamp neúspěchu, ...]
RATE_LIMIT_MAX_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 300  # 5 minut

# Druhý limit podle SAMOTNÉHO jména (bez ohledu na IP) - limit podle
# (name, IP) jde obejít střídáním IP / podvrženou hlavičkou X-Forwarded-For.
# Počítají se jen NEÚSPĚŠNÉ pokusy (špatný PIN ve verify, catalog/prices,
# orders/sync i change-pin, viz record_failed_attempt), takže běžný provoz
# přihlášené prodejny (otevření appky, ceny, objednávky) limit nevyčerpá.
_name_failed_attempts = defaultdict(list)  # name -> [timestamp, ...]
NAME_FAIL_MAX_ATTEMPTS = 20
NAME_FAIL_WINDOW_SECONDS = 3600  # 1 hodina

# Čištění prázdných klíčů, aby slovníky v paměti nerostly donekonečna
# (každé nové jméno/IP = nový klíč).
_RATE_LIMIT_PRUNE_EVERY_SECONDS = 600
_rate_limit_last_prune = 0.0


def _client_ip():
    if not has_request_context():
        return ''
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or ''


def _over_limit(store, key, window, max_attempts, now):
    attempts = store.get(key)  # .get, ne [] - kontrola nemá zakládat klíče
    if not attempts:
        return False
    attempts[:] = [t for t in attempts if now - t < window]
    return len(attempts) >= max_attempts


def check_rate_limit(name):
    """
    Vrátí True, pokud se smí ověřit jméno+PIN (požadavek je povolen), nebo
    False, pokud byl limit překročen - volající by měl odpovědět 429 a pokus
    dál neověřovat. Sama NIC nezaznamenává; neúspěchy zapisuje
    record_failed_attempt().

    False vrátí, když má:
      - dvojice (jméno, IP) v posledních RATE_LIMIT_WINDOW_SECONDS
        RATE_LIMIT_MAX_ATTEMPTS a víc neúspěšných pokusů, nebo
      - samotné jméno (bez ohledu na IP) v poslední hodině
        NAME_FAIL_MAX_ATTEMPTS a víc neúspěšných pokusů.
    """
    now = time.time()
    _prune_rate_limits(now)
    name_key = (name or '').strip().lower()
    if _over_limit(_name_failed_attempts, name_key,
                   NAME_FAIL_WINDOW_SECONDS, NAME_FAIL_MAX_ATTEMPTS, now):
        return False
    if _over_limit(_rate_limit_attempts, (name_key, _client_ip()),
                   RATE_LIMIT_WINDOW_SECONDS, RATE_LIMIT_MAX_ATTEMPTS, now):
        return False
    return True


def record_failed_attempt(name):
    """Zaznamená neúspěšné ověření jméno+PIN do obou limitů (jméno+IP i jméno)."""
    now = time.time()
    name_key = (name or '').strip().lower()
    _name_failed_attempts[name_key].append(now)
    _rate_limit_attempts[(name_key, _client_ip())].append(now)


INTERNAL_ERROR_MESSAGE = 'Interní chyba serveru, zkuste to prosím později.'


def internal_error(where):
    """
    Obecná odpověď 500 pro veřejné endpointy - interní text výjimky (str(e))
    se klientovi neposílá. Do logu (Render) jde jen typ výjimky, kód chyby
    Postgresu a místa v kódu (soubor/řádek/zdrojový řádek) - NE text výjimky
    ani hodnoty proměnných, protože ty můžou obsahovat PIN nebo jiná data
    z požadavku. Volat jen uvnitř bloku `except`.
    """
    exc = sys.exc_info()[1]
    app.logger.error('Chyba v %s: %s%s\n%s', where, type(exc).__name__,
                     f" (pgcode {exc.pgcode})" if getattr(exc, 'pgcode', None) else '',
                     ''.join(traceback.format_tb(exc.__traceback__)) if exc else '')
    return jsonify({'error': INTERNAL_ERROR_MESSAGE}), 500


def parse_name_pin_body():
    """
    Načte JSON tělo s name+pin pro /verify, /catalog/prices a /orders/sync.
    Vrací (data, name, pin), nebo None, když tělo není JSON objekt nebo
    name/pin je jiný typ než text (číslo, bool, seznam, objekt).

    Chybějící name/pin nebo null se bere jako prázdný text (= neplatné
    přihlášení, ne 400): appka po smazání odmítnutého PINu posílá u
    objednávky pin: null a na odpověď 401 "Neplatné přihlášení prodejny"
    reaguje výzvou k novému přihlášení (handleStorePinRejected).
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None
    name = data.get('name')
    pin = data.get('pin')
    name = '' if name is None else name
    pin = '' if pin is None else pin
    if not isinstance(name, str) or not isinstance(pin, str):
        return None
    return data, name.strip(), pin.strip()


def _prune_rate_limits(now):
    global _rate_limit_last_prune
    if now - _rate_limit_last_prune < _RATE_LIMIT_PRUNE_EVERY_SECONDS:
        return
    _rate_limit_last_prune = now
    for store, window in ((_rate_limit_attempts, RATE_LIMIT_WINDOW_SECONDS),
                          (_name_failed_attempts, NAME_FAIL_WINDOW_SECONDS)):
        for key in list(store.keys()):
            fresh = [t for t in store[key] if now - t < window]
            if fresh:
                store[key] = fresh
            else:
                del store[key]

# ═════════════════════════════════════════════════════════════════════
# DATABÁZE (PostgreSQL – Neon.tech)
# ═════════════════════════════════════════════════════════════════════
# DATABASE_URL se nastavuje VÝHRADNĚ jako env proměnná (Render → Settings →
# Environment), nikdy napevno v kódu – jde o produkční přístupové údaje.

DATABASE_URL = os.environ.get('DATABASE_URL')

def get_db():
    if not DATABASE_URL:
        raise RuntimeError('DATABASE_URL není nastavena (env proměnná).')
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)

def load_orders():
    """Načíst všechny objednávky z databáze (camelCase klíče pro frontend)."""
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute('SELECT * FROM orders ORDER BY date DESC')
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()
    return [
        {
            'id': r['id'],
            'storeId': r['store_id'],
            'storeName': r['store_name'],
            'date': r['date'].isoformat() if r['date'] else None,
            'items': r['items'],
            'nc': float(r['nc']) if r['nc'] is not None else 0,
            'marze': float(r['marze']) if r['marze'] is not None else 0,
            'moc': float(r['moc']) if r['moc'] is not None else 0,
            'delivery': r['delivery'],
            'status': r['status'],
            'hasExchange': r['has_exchange'],
            # Stav e-mailu do A-GROSS (NULL = objednávka z doby před e-maily).
            'emailStatus': r.get('email_status'),
            'emailSentAt': r['email_sent_at'].isoformat() if r.get('email_sent_at') else None,
            'createdAt': r['created_at'].isoformat() if r.get('created_at') else None,
        }
        for r in rows
    ]

# ═════════════════════════════════════════════════════════════════════
# API ENDPOINTS
# ═════════════════════════════════════════════════════════════════════

@app.route('/api/db/init', methods=['POST'])
@require_admin_key
def db_init():
    """Vytvoří databázové tabulky (pokud ještě neexistují)."""
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('''
                CREATE TABLE IF NOT EXISTS stores (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    chain TEXT,
                    manager TEXT,
                    phone TEXT,
                    address TEXT,
                    ico TEXT,
                    dic TEXT,
                    email TEXT,
                    hours_week TEXT,
                    hours_weekend TEXT,
                    note TEXT,
                    lat DOUBLE PRECISION,
                    lon DOUBLE PRECISION,
                    city TEXT,
                    population INTEGER,
                    created_at TIMESTAMPTZ DEFAULT now()
                )
            ''')
            # CREATE TABLE IF NOT EXISTS nedoplní sloupce do už existující
            # tabulky – starší nasazení mohly vzniknout před přidáním
            # lat/lon/city/population, proto je doplníme explicitně.
            cur.execute('ALTER TABLE stores ADD COLUMN IF NOT EXISTS lat DOUBLE PRECISION')
            cur.execute('ALTER TABLE stores ADD COLUMN IF NOT EXISTS lon DOUBLE PRECISION')
            cur.execute('ALTER TABLE stores ADD COLUMN IF NOT EXISTS city TEXT')
            cur.execute('ALTER TABLE stores ADD COLUMN IF NOT EXISTS population INTEGER')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY,
                    store_id TEXT,
                    store_name TEXT,
                    date TIMESTAMPTZ,
                    items JSONB,
                    nc NUMERIC,
                    marze NUMERIC,
                    moc NUMERIC,
                    delivery TEXT,
                    status TEXT,
                    has_exchange BOOLEAN DEFAULT false,
                    created_at TIMESTAMPTZ DEFAULT now()
                )
            ''')
            # Stav e-mailu objednávky (viz deliver_order_email).
            cur.execute(ORDER_EMAIL_COLUMNS_SQL)
            cur.execute('''
                CREATE TABLE IF NOT EXISTS sos_exchanges (
                    id SERIAL PRIMARY KEY,
                    store_id TEXT,
                    old_kod TEXT,
                    new_kod TEXT,
                    date TIMESTAMPTZ,
                    created_at TIMESTAMPTZ DEFAULT now()
                )
            ''')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS notifications (
                    id SERIAL PRIMARY KEY,
                    text TEXT,
                    created_at TIMESTAMPTZ DEFAULT now(),
                    active BOOLEAN DEFAULT true
                )
            ''')
            conn.commit()
            cur.close()
        finally:
            conn.close()

        return jsonify({
            'success': True,
            'message': 'Tabulky stores, orders, sos_exchanges, notifications jsou připraveny'
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ═════════════════════════════════════════════════════════════════════
# E-MAIL OBJEDNÁVEK (Brevo, transakční API v3 přes HTTPS)
# ═════════════════════════════════════════════════════════════════════
# Bezplatný Render blokuje odchozí SMTP porty, proto se e-mail posílá přes
# HTTPS API. Konfigurace VÝHRADNĚ z env proměnných (Render → Environment):
#   MAIL_API_KEY    – API klíč Brevo (tajné; NIKDY se neloguje, neposílá
#                     v odpovědi API ani neukládá do DB)
#   MAIL_FROM       – ověřený odesílatel, např. sos@mail.a-gross.eu
#   MAIL_FROM_NAME  – jméno odesílatele, např. A-GROSS SOS
#   MAIL_REPLY_TO   – adresa pro odpovědi, např. litvin@a-gross.cz
#   ORDER_MAIL_TO   – příjemci oddělení čárkou
#
# Ochrana proti dvojitému e-mailu: orders.email_status
#   'pending' (čeká) → 'sending' (atomicky zabráno jedním požadavkem) →
#   'sent' / 'failed'. NULL = objednávka z doby před e-maily (neřeší se).
# Odesílá jen ten, komu UPDATE ... WHERE email_status IN ('pending','failed')
# vrátí řádek - dva současné požadavky tak pošlou nejvýš jeden e-mail.

BREVO_SEND_URL = 'https://api.brevo.com/v3/smtp/email'
MAIL_TIMEOUT_SECONDS = 8
ADMIN_PANEL_URL = 'https://standa0262.github.io/agross-sos/AGROSS_SOS_ADMIN.html'
_SAFE_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,40}$')
_email_columns_ready = False


def _mail_config():
    """Konfigurace e-mailu z prostředí - čte se až při odeslání (změna v
    Renderu se projeví bez úpravy kódu)."""
    return {
        'api_key': (os.environ.get('MAIL_API_KEY') or '').strip(),
        'from': (os.environ.get('MAIL_FROM') or '').strip(),
        'from_name': (os.environ.get('MAIL_FROM_NAME') or 'A-GROSS SOS').strip(),
        'reply_to': (os.environ.get('MAIL_REPLY_TO') or '').strip(),
        'to': [a.strip() for a in (os.environ.get('ORDER_MAIL_TO') or '').split(',') if a.strip()],
    }


def _mail_missing_config(cfg):
    """Názvy chybějících proměnných (jen NÁZVY, nikdy hodnoty)."""
    missing = []
    if not cfg['api_key']:
        missing.append('MAIL_API_KEY')
    if not cfg['from']:
        missing.append('MAIL_FROM')
    if not cfg['to']:
        missing.append('ORDER_MAIL_TO')
    return missing


def _mail_log(msg):
    print(msg, flush=True)


BREVO_ERROR_LOG_MAX = 300
_BREVO_KEY_RE = re.compile(r'x(?:keysib|smtpsib)-[A-Za-z0-9-]+')


def _brevo_error_text(body, data, api_key):
    """
    Zkrácený text chyby z odpovědi Brevo pro log (max BREVO_ERROR_LOG_MAX
    znaků). Bere jen tělo odpovědi - nikdy hlavičky požadavku ani odpovědi.
    API klíč se z textu vymaže DŘÍV, než se zkracuje, i kdyby ho Brevo
    v odpovědi zopakovalo (např. "Key not found: ...").
    """
    msg = data.get('message') if isinstance(data, dict) else None
    if isinstance(msg, str) and msg.strip():
        text = msg
    else:
        text = (body or b'').decode('utf-8', 'replace')
    if api_key:
        text = text.replace(api_key, '***')
    text = _BREVO_KEY_RE.sub('***', text)
    text = re.sub(r'\s+', ' ', re.sub(r'[\x00-\x1f\x7f]', ' ', text)).strip()
    return text[:BREVO_ERROR_LOG_MAX]


def send_brevo_email(subject, html_body, text_body, log_ref):
    """
    Pošle e-mail přes Brevo (POST /v3/smtp/email), synchronně s časovým
    limitem MAIL_TIMEOUT_SECONDS. Vrací (ok, message_id, reason), kde reason
    je krátký bezpečný kód ('not_configured', 'timeout', 'http_401_unauthorized',
    ...) - nikdy neobsahuje klíč ani text odpovědi Brevo. Do LOGU (ne do
    odpovědi API) jde při chybě i zkrácený text z těla odpovědi Brevo,
    bez klíče (viz _brevo_error_text).
    """
    cfg = _mail_config()
    missing = _mail_missing_config(cfg)
    if missing:
        _mail_log(f'E-mail {log_ref} neodeslán: není nastaveno {", ".join(missing)}')
        return False, None, 'not_configured'

    payload = {
        'sender': {'name': cfg['from_name'], 'email': cfg['from']},
        'to': [{'email': a} for a in cfg['to']],
        'subject': subject,
        'htmlContent': html_body,
        'textContent': text_body,
        'tags': ['objednavka'],
    }
    if cfg['reply_to']:
        payload['replyTo'] = {'email': cfg['reply_to']}

    req = urllib.request.Request(
        BREVO_SEND_URL,
        data=json.dumps(payload).encode('utf-8'),
        method='POST',
        headers={
            'api-key': cfg['api_key'],
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        },
    )
    status, body = None, b''
    try:
        with urllib.request.urlopen(req, timeout=MAIL_TIMEOUT_SECONDS) as resp:
            status = resp.status
            body = resp.read(4096)
    except urllib.error.HTTPError as http_err:
        status = http_err.code
        try:
            body = http_err.read(4096)
        except Exception:
            body = b''
    except Exception as net_err:
        # Jen typ výjimky - text může obsahovat detaily požadavku.
        timeout = isinstance(net_err, (socket.timeout, TimeoutError)) or \
            isinstance(getattr(net_err, 'reason', None), (socket.timeout, TimeoutError))
        reason = 'timeout' if timeout else 'network'
        _mail_log(f'E-mail {log_ref} selhal: {reason} ({type(net_err).__name__})')
        return False, None, reason

    try:
        data = json.loads(body.decode('utf-8')) if body else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}

    if status in (200, 201, 202):
        message_id = data.get('messageId')
        message_id = str(message_id)[:200] if message_id else None
        _mail_log(f'E-mail {log_ref} odeslán (HTTP {status}, messageId {message_id})')
        return True, message_id, 'sent'

    code = data.get('code')
    code = code if isinstance(code, str) and _SAFE_CODE_RE.match(code) else ''
    detail = _brevo_error_text(body, data, cfg['api_key'])
    _mail_log(f'E-mail {log_ref} selhal: HTTP {status}{" " + code if code else ""}'
              + (f' - {detail}' if detail else ''))
    return False, None, f'http_{status}' + (f'_{code}' if code else '')


def _kc(value):
    """1681.2 -> '1 681,20 Kč' (nezlomitelné mezery)."""
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        v = 0.0
    return f'{v:,.2f}'.replace(',', ' ').replace('.', ',') + ' Kč'


def _qty_str(qty):
    try:
        q = float(qty or 0)
    except (TypeError, ValueError):
        return '0'
    return str(int(q)) if q == int(q) else f'{q:g}'.replace('.', ',')


def _clean_text(value, limit=200):
    """Text od klienta do e-mailu: bez řídicích znaků, zkrácený."""
    s = '' if value is None else str(value)
    s = ''.join(ch if ch >= ' ' else ' ' for ch in s).strip()
    return s[:limit]


def _to_prague_time(dt):
    """UTC -> středoevropský čas (letní čas EU: poslední neděle v březnu
    až poslední neděle v říjnu, 01:00 UTC). Bez závislosti na tzdata."""
    utc = dt.astimezone(timezone.utc)

    def last_sunday(month):
        d = datetime(utc.year, month, 31, 1, 0, tzinfo=timezone.utc)
        return d - timedelta(days=(d.weekday() + 1) % 7)

    summer = last_sunday(3) <= utc < last_sunday(10)
    return utc.astimezone(timezone(timedelta(hours=2 if summer else 1)))


def _format_order_date(value):
    """ISO datum objednávky -> '27. 11. 2026 10:03' (pražský čas)."""
    dt = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            dt = None
    if dt is None:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = _to_prague_time(dt)
    return f'{dt.day}. {dt.month}. {dt.year} {dt.hour:02d}:{dt.minute:02d}'


def build_order_email(order, store, test=False):
    """
    Sestaví (předmět, HTML, text) e-mailu objednávky.

    order = řádek tabulky orders (id, store_id, store_name, date, items, nc,
    marze, moc, delivery, has_exchange); ceny v items jsou už serverově
    přepočtené. store = řádek stores (id, name, chain, address) nebo None.
    ZÁMĚRNĚ bez osobních údajů (vedoucí, telefon, e-mail prodejny, PIN) -
    ty jsou v admin panelu. Vše, co pochází od klienta, se v HTML escapuje.
    """
    order_id = _clean_text(order.get('id'), 60)
    store_name = _clean_text(order.get('store_name') or (store or {}).get('name') or '?', 200)
    address = _clean_text((store or {}).get('address'), 200)
    store_ref = _clean_text((store or {}).get('id') or order.get('store_id'), 60)
    chain = (store or {}).get('chain')
    packaging = 'celofán' if get_packaging_for_chain(chain) == 'celofan' else 'krabička'
    date_str = _format_order_date(order.get('date'))
    delivery = _clean_text(order.get('delivery'), 80) or '–'
    exchange = 'ano' if order.get('has_exchange') else 'ne'

    rows = []
    total_qty = 0.0
    for it in (order.get('items') or []):
        if not isinstance(it, dict):
            continue
        kod = _clean_text(it.get('kod'), 30)
        nazev = _clean_text(it.get('nazev') or kod, 120)
        try:
            qty = float(it.get('qty') or 0)
        except (TypeError, ValueError):
            qty = 0.0
        unit_nc = float(it.get('nc') or 0)
        unit_moc = float(it.get('moc') or 0)
        total_qty += qty
        rows.append((kod, nazev, qty, unit_nc, unit_nc * qty, unit_moc))

    nc = float(order.get('nc') or 0)
    marze = float(order.get('marze') or 0)
    moc = float(order.get('moc') or 0)
    marze_pct = f'{(marze / moc * 100):.1f}'.replace('.', ',') if moc > 0 else '0'

    prefix = '[TEST] ' if test else ''
    subject = _clean_text(f'{prefix}Objednávka č. {order_id} – {store_name}', 250)

    e = html.escape
    td = 'padding:6px 8px;border:1px solid #ddd;'
    tdr = td + 'text-align:right;white-space:nowrap;'
    th = 'padding:6px 8px;border:1px solid #ccc;background:#f3efe7;text-align:left;'
    thr = th + 'text-align:right;'
    item_rows = ''.join(
        f'<tr><td style="{td}white-space:nowrap">{e(kod)}</td><td style="{td}">{e(nazev)}</td>'
        f'<td style="{tdr}">{_qty_str(qty)}</td><td style="{tdr}">{_kc(unc)}</td>'
        f'<td style="{tdr}">{_kc(lnc)}</td><td style="{tdr}">{_kc(umoc)}</td></tr>'
        for kod, nazev, qty, unc, lnc, umoc in rows
    )
    test_banner = ('<p style="background:#fff3cd;padding:8px 10px;border-radius:6px">'
                   '<strong>ZKUŠEBNÍ E-MAIL</strong> – nejde o skutečnou objednávku.</p>') if test else ''
    html_body = f'''<!doctype html><html><body style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#222">
{test_banner}<h2 style="margin:0 0 6px;font-size:18px">Objednávka A-GROSS SOS č. {e(order_id)}</h2>
<p style="margin:0 0 4px">{e(date_str)} · <strong>{e(store_name)}</strong>{f' (ID {e(store_ref)})' if store_ref else ''}</p>
{f'<p style="margin:0 0 4px">Adresa: {e(address)}</p>' if address else ''}
<p style="margin:0 0 12px">Dodání: <strong>{e(delivery)}</strong> · Výměna ležáků: {exchange}</p>
<table style="border-collapse:collapse;font-size:13px">
<tr><th style="{th}">Kód</th><th style="{th}">Název</th><th style="{thr}">Ks</th><th style="{thr}">NC/ks</th><th style="{thr}">NC celkem</th><th style="{thr}">MOC/ks</th></tr>
{item_rows}
<tr><td style="{td}"></td><td style="{td}"><strong>Celkem</strong></td><td style="{tdr}"><strong>{_qty_str(total_qty)}</strong></td><td style="{td}"></td><td style="{tdr}"><strong>{_kc(nc)}</strong></td><td style="{td}"></td></tr>
</table>
<p style="margin:12px 0 4px">MOC celkem (vč. DPH): <strong>{_kc(moc)}</strong> · Marže prodejny: {_kc(marze)} ({marze_pct} %)</p>
<p style="margin:0 0 4px;color:#666">Ceny přepočítal server podle ceníku sítě (balení: {packaging}).</p>
<p style="margin:0 0 4px">Detail v adminu: <a href="{ADMIN_PANEL_URL}">{ADMIN_PANEL_URL}</a></p>
<p style="margin:14px 0 0;color:#888;font-size:12px">Odesláno automaticky z A-GROSS SOS.</p>
</body></html>'''

    lines = []
    if test:
        lines += ['ZKUŠEBNÍ E-MAIL – nejde o skutečnou objednávku.', '']
    lines += [
        f'Objednávka A-GROSS SOS č. {order_id}',
        f'{date_str} · {store_name}' + (f' (ID {store_ref})' if store_ref else ''),
    ]
    if address:
        lines.append(f'Adresa: {address}')
    lines += [f'Dodání: {delivery} · Výměna ležáků: {exchange}', '']
    for kod, nazev, qty, unc, lnc, umoc in rows:
        lines.append(f'{kod}  {nazev}')
        lines.append(f'    {_qty_str(qty)} ks × {_kc(unc)} = {_kc(lnc)}   (MOC/ks {_kc(umoc)})')
    lines += [
        '',
        f'Celkem: {_qty_str(total_qty)} ks · NC {_kc(nc)}',
        f'MOC celkem (vč. DPH): {_kc(moc)} · Marže prodejny: {_kc(marze)} ({marze_pct} %)',
        f'Ceny přepočítal server podle ceníku sítě (balení: {packaging}).',
        f'Detail v adminu: {ADMIN_PANEL_URL}',
        '',
        'Odesláno automaticky z A-GROSS SOS.',
    ]
    text_body = '\n'.join(lines).replace(' ', ' ')
    return subject, html_body, text_body


ORDER_EMAIL_COLUMNS_SQL = (
    'ALTER TABLE orders '
    'ADD COLUMN IF NOT EXISTS email_status TEXT, '
    'ADD COLUMN IF NOT EXISTS email_sent_at TIMESTAMPTZ, '
    'ADD COLUMN IF NOT EXISTS email_message_id TEXT'
)


def ensure_order_email_columns():
    """Doplní e-mailové sloupce do orders (jednou za běh procesu) - aby
    nasazení nového kódu fungovalo i bez ručního /api/db/init."""
    global _email_columns_ready
    if _email_columns_ready:
        return
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute(ORDER_EMAIL_COLUMNS_SQL)
        conn.commit()
        cur.close()
    finally:
        conn.close()
    _email_columns_ready = True


def deliver_order_email(order_id, admin_resend=False):
    """
    Pošle e-mail k uložené objednávce, pokud ještě neodešel. Vrací jeden
    z výsledků: 'sent' (odeslán teď), 'already_sent', 'failed',
    'not_configured', 'in_progress', 'not_found', 'legacy' (stará
    objednávka bez email_status - automaticky se neposílá).

    admin_resend=True (tlačítko v adminu) zabere i objednávku ve stavu
    'sending' (zaseknutou) nebo NULL (stará objednávka); 'sent' nikdy.
    """
    cfg = _mail_config()
    configured = not _mail_missing_config(cfg)
    conn = get_db()
    try:
        cur = conn.cursor()
        row = None
        if configured:
            if admin_resend:
                cur.execute("""
                    UPDATE orders SET email_status = 'sending'
                    WHERE id = %s AND (email_status IS NULL OR email_status <> 'sent')
                    RETURNING *
                """, (order_id,))
            else:
                cur.execute("""
                    UPDATE orders SET email_status = 'sending'
                    WHERE id = %s AND email_status IN ('pending', 'failed')
                    RETURNING *
                """, (order_id,))
            row = cur.fetchone()
            conn.commit()
        if row is None:
            cur.execute('SELECT email_status FROM orders WHERE id = %s', (order_id,))
            st = cur.fetchone()
            cur.close()
            if not st:
                return 'not_found'
            if st['email_status'] == 'sent':
                return 'already_sent'
            if not configured:
                _mail_log(f'E-mail objednávky {order_id} neodeslán: není nastaveno '
                          f'{", ".join(_mail_missing_config(cfg))}')
                return 'not_configured'
            if st['email_status'] is None:
                return 'legacy'
            return 'in_progress' if st['email_status'] == 'sending' else 'failed'
        cur.execute('SELECT id, name, chain, address FROM stores WHERE id = %s', (row['store_id'],))
        store = cur.fetchone()
        cur.close()
    finally:
        conn.close()

    ok, message_id = False, None
    try:
        subject, html_body, text_body = build_order_email(row, store)
        ok, message_id, _ = send_brevo_email(subject, html_body, text_body, f'objednávky {order_id}')
    except Exception as build_err:
        _mail_log(f'E-mail objednávky {order_id} selhal: {type(build_err).__name__}')
        ok = False

    conn = get_db()
    try:
        cur = conn.cursor()
        if ok:
            cur.execute("""
                UPDATE orders SET email_status = 'sent', email_sent_at = NOW(), email_message_id = %s
                WHERE id = %s
            """, (message_id, order_id))
        else:
            cur.execute("UPDATE orders SET email_status = 'failed' WHERE id = %s", (order_id,))
        conn.commit()
        cur.close()
    finally:
        conn.close()
    return 'sent' if ok else 'failed'


@app.route('/api/orders/sync', methods=['POST'])
@require_store_key
def sync_order():
    """
    Příjem objednávky z offline režimu.
    
    Postup:
    1. Přijmout objednávku z mobilní aplikace
    2. Uložit do databáze
    3. Označit jako "synced"
    4. Odeslat potvrzení
    
    JSON struktura (nc/marze/moc jsou zde jen pro čitelnost - server je VŽDY
    přepočítá z PRICE_TABLE podle kódu položky a sítě prodejny; hodnoty
    poslané klientem se ignorují, aby nešlo objednávku podvrhnout cenou;
    storeId/storeName jsou taky jen orientační - server dohledá autoritativní
    prodejnu podle name+pin, viz níž):
    {
        "storeId": "123",
        "storeName": "Coopmark – HCM",
        "items": [
            {"kod": "276921", "nazev": "Kim Organ", "nc": 39.44, "qty": 5},
            ...
        ],
        "nc": 197.20,
        "marze": 281.80,
        "moc": 479.00,
        "date": "2026-06-18T10:30:00Z",
        "status": "new",
        "name": "Koloniál Novák",
        "pin": "1234"
    }
    """
    try:
        parsed = parse_name_pin_body()
        if parsed is None:
            return jsonify({'error': 'Neplatný požadavek.'}), 400
        order, name, pin = parsed

        # STORE_APP_KEY (@require_store_key) je záměrně veřejný - je natvrdo
        # v klientském JS appky, takže sám o sobě neprokazuje, že objednávka
        # přišla od konkrétní přihlášené prodejny. Ověř proto navíc name+pin
        # stejně jako /api/registrations/verify a /api/catalog/prices - a se
        # STEJNÝM rate limitem (jinak by šlo tuhle trojici endpointů zkoušet
        # dohromady 3x rychleji než jeden).
        if not check_rate_limit(name):
            return jsonify({'error': 'Příliš mnoho pokusů, zkuste to znovu za pár minut.'}), 429

        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT id FROM registrations
                WHERE pin = %s AND name = %s AND approved = TRUE
            """, (pin, name))
            reg_row = cur.fetchone()
            cur.close()
        finally:
            conn.close()
        if not reg_row:
            record_failed_attempt(name)
            return jsonify({'error': 'Neplatné přihlášení prodejny'}), 401

        # Validace
        if not order.get('items'):
            return jsonify({'error': 'Chybí items'}), 400

        # Nedůvěřuj storeId/storeName, které pošle appka, pro určení, čí je
        # to objednávka - dohledej "pravou" prodejnu server-side podle
        # ověřeného jména (stejný princip jako get_packaging_for_registration).
        store_id, store_name, chain = resolve_authoritative_store(
            name, order.get('storeId'), order.get('storeName')
        )
        if not store_id:
            return jsonify({'error': 'Chybí storeId nebo items'}), 400

        packaging = get_packaging_for_chain(chain)

        # Autoritativní přepočet cen ze serverového PRICE_TABLE. Hodnoty
        # nc/marze/moc poslané klientem se IGNORUJÍ - objednávku jinak šlo
        # podvrhnout libovolnou cenou, protože STORE_APP_KEY je veřejný.
        try:
            items, nc, marze, moc = recompute_order_pricing(order.get('items'), packaging)
        except ValueError as bad_kod:
            return jsonify({'error': f'Neznámý kód produktu v objednávce: {bad_kod}'}), 400

        order_id = str(order.get('id') or f"ORD-{int(datetime.now().timestamp()*1000)}")

        # Idempotence: appka posílá objednávku znovu se STEJNÝM id ("Zkusit
        # znovu", automatický pokus po startu, když minule nedostala odpověď).
        # Proto ON CONFLICT DO NOTHING místo dřívějšího DO UPDATE - opakované
        # odeslání nesmí přepsat objednávku, kterou už admin mezitím
        # zpracoval (status apod.). Stejné id od JINÉ prodejny = 409.
        ensure_order_email_columns()
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('''
                INSERT INTO orders (id, store_id, store_name, date, items, nc, marze, moc, delivery, status, has_exchange, email_status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')
                ON CONFLICT (id) DO NOTHING
                RETURNING id
            ''', (
                order_id,
                store_id,
                store_name,
                order.get('date') or datetime.now().isoformat(),
                Json(items),
                nc,
                marze,
                moc,
                order.get('delivery'),
                order.get('status', 'new'),
                bool(order.get('hasExchange', False)),
            ))
            inserted = cur.fetchone() is not None
            if not inserted:
                cur.execute('SELECT store_id FROM orders WHERE id = %s', (order_id,))
                existing = cur.fetchone()
                if not existing or str(existing['store_id']) != str(store_id):
                    cur.close()
                    return jsonify({'error': 'Objednávka s tímto číslem už existuje u jiné prodejny.'}), 409
            conn.commit()
            cur.close()
        finally:
            conn.close()

        # E-mail do A-GROSS (synchronně, max. MAIL_TIMEOUT_SECONDS). Objednávka
        # je už uložená - chyba e-mailu ji nesmí shodit, appka při
        # email_sent: false nabídne ruční odeslání. Opakované odeslání téže
        # objednávky e-mail znovu nepošle (jen po předchozím selhání).
        try:
            email_result = deliver_order_email(order_id)
        except Exception:
            _mail_log(f'E-mail objednávky {order_id} selhal: {type(sys.exc_info()[1]).__name__}')
            email_result = 'failed'

        # nc/marze/moc = serverový přepočet - appka si jimi doplní historii
        # (objednávka mohla odejít bez načtených nákupních cen).
        return jsonify({
            'success': True,
            'message': 'Objednávka přijata' if inserted else 'Objednávka už byla přijata dříve',
            'orderId': order_id,
            'duplicate': not inserted,
            'nc': nc,
            'marze': marze,
            'moc': moc,
            'email_sent': email_result in ('sent', 'already_sent'),
        }), 201

    except Exception:
        return internal_error('orders/sync')

@app.route('/api/orders/<order_id>/resend-email', methods=['POST'])
@require_admin_key
def resend_order_email(order_id):
    """Admin: znovu poslat e-mail objednávky, který neodešel (nebo se
    zasekl). Už odeslaný e-mail se znovu neposílá."""
    try:
        ensure_order_email_columns()
        result = deliver_order_email(order_id, admin_resend=True)
        if result == 'not_found':
            return jsonify({'success': False, 'error': 'Objednávka nenalezena'}), 404
        return jsonify({
            'success': True,
            'email_sent': result in ('sent', 'already_sent'),
            'alreadySent': result == 'already_sent',
            'result': result,
        }), 200
    except Exception:
        return internal_error('orders/resend-email')


@app.route('/api/admin/test-email', methods=['POST'])
@require_admin_key
def admin_test_email():
    """Admin: zkušební e-mail na ORDER_MAIL_TO (předmět začíná [TEST]).
    Nezakládá objednávku ani nic nemění v DB."""
    try:
        sample_items = []
        for kod, qty in (('S276921', 2), ('S80415', 1)):
            price = PRICE_TABLE[kod]
            sample_items.append({'kod': kod, 'nazev': f'Zkušební položka {kod}', 'qty': qty,
                                 'nc': price['ncKrabicka'], 'moc': price['moc']})
        nc = round(sum(i['nc'] * i['qty'] for i in sample_items), 2)
        moc = round(sum(i['moc'] * i['qty'] for i in sample_items), 2)
        order = {
            'id': 'TEST-' + datetime.now().strftime('%Y%m%d%H%M%S'),
            'store_id': 'test',
            'store_name': 'TEST – zkušební prodejna',
            'date': datetime.now(timezone.utc).isoformat(),
            'items': sample_items,
            'nc': nc, 'marze': round(moc - nc, 2), 'moc': moc,
            'delivery': 'Ihned / do 24 hodin',
            'has_exchange': False,
        }
        store = {'id': 'test', 'name': 'zkušební prodejna', 'chain': None, 'address': 'Testovací 1, Olomouc'}
        subject, html_body, text_body = build_order_email(order, store, test=True)
        ok, message_id, reason = send_brevo_email(subject, html_body, text_body, 'zkušební')
        return jsonify({'email_sent': ok, 'messageId': message_id, 'result': reason}), 200
    except Exception:
        return internal_error('admin/test-email')


@app.route('/api/orders/<order_id>', methods=['DELETE'])
@require_admin_key
def delete_order(order_id):
    """Smaže JEDNU objednávku podle id (např. testovací) - jen admin.
    404, když neexistuje; v odpovědi jen id a název prodejny."""
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('DELETE FROM orders WHERE id = %s RETURNING id, store_name', (str(order_id),))
            row = cur.fetchone()
            conn.commit()
            cur.close()
        finally:
            conn.close()
        if not row:
            return jsonify({'error': 'Objednávka nenalezena'}), 404
        return jsonify({'success': True, 'id': row['id'], 'storeName': row['store_name']}), 200
    except Exception:
        return internal_error('orders/delete')


@app.route('/api/orders', methods=['GET'])
@require_admin_key
def get_orders():
    """
    Všechny objednávky v období.
    Query params:
        from_date: YYYY-MM-DD
        to_date: YYYY-MM-DD
        store_id: filtrovat podle cửa hàng
        network: filtrovat podle sítě (Provector, MO Partner)
    """
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        store_id = request.args.get('store_id')
        network = request.args.get('network')
        
        orders = load_orders()
        
        # Filtrovat podle datumu
        if from_date:
            orders = [o for o in orders if o.get('date', '') >= from_date + 'T00:00:00']
        if to_date:
            orders = [o for o in orders if o.get('date', '') <= to_date + 'T23:59:59']
        
        # Filtrovat podle obchodu
        if store_id:
            orders = [o for o in orders if o.get('storeId') == store_id]
        
        # Filtrovat podle sítě
        if network:
            orders = [o for o in orders if network in o.get('storeName', '')]
        
        return jsonify({
            'success': True,
            'count': len(orders),
            'orders': orders
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500

def resolve_sync_chain(existing_chain, payload):
    """
    Jakou síť (stores.chain) uložit při POST /api/stores/sync.
    existing_chain - hodnota v DB (None = prodejna ještě neexistuje).
    Neprázdná uložená síť se tudy NIKDY nepřepíše (bez výjimek) - jinak by
    ji přepsal formulář s neaktuální / prázdnou hodnotou (stalo se
    u jednotaostroh-013). Síť mění jen admin přes /api/stores/update.
    """
    if (existing_chain or '').strip():
        return existing_chain
    if 'chain' not in payload:
        return existing_chain
    return payload.get('chain')


@app.route('/api/stores/sync', methods=['POST'])
@require_store_key
def sync_store():
    """
    Uložení/aktualizace prodejny.

    JSON struktura:
    {
        "id": "1781773557752",
        "name": "Coop Třinec",
        "chain": "Coop",
        "manager": "Jana Nováková",
        "phone": "+420 777 100 200",
        "address": "Nádražní 12, 739 61 Třinec",
        "ico": "12345678",
        "dic": "CZ12345678",
        "email": "prodejna@example.cz",
        "hoursWeek": "7:00–19:00",
        "hoursWeekend": "8:00–12:00",
        "note": "Dodávat v úterý"
    }

    Ochrana sítě (stores.chain): u EXISTUJÍCÍ prodejny se neprázdný chain
    nikdy nepřepíše - ani prázdným, ani jiným, ani když ho klient vůbec
    nepošle. Formulář "Upravit prodejnu" chain neposílá; síť mění jen admin
    přes /api/stores/update. Nová prodejna se založí s chain z požadavku.
    """
    try:
        store = request.json

        if not store.get('id') or not store.get('name'):
            return jsonify({'error': 'Chybí id nebo name'}), 400

        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('SELECT chain FROM stores WHERE id = %s FOR UPDATE', (str(store.get('id')),))
            existing = cur.fetchone()
            chain = resolve_sync_chain(existing['chain'] if existing else None, store)
            cur.execute('''
                INSERT INTO stores (id, name, chain, manager, phone, address, ico, dic, email, hours_week, hours_weekend, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    chain = EXCLUDED.chain,
                    manager = EXCLUDED.manager,
                    phone = EXCLUDED.phone,
                    address = EXCLUDED.address,
                    ico = EXCLUDED.ico,
                    dic = EXCLUDED.dic,
                    email = EXCLUDED.email,
                    hours_week = EXCLUDED.hours_week,
                    hours_weekend = EXCLUDED.hours_weekend,
                    note = EXCLUDED.note
            ''', (
                str(store.get('id')),
                store.get('name'),
                chain,
                store.get('manager'),
                store.get('phone'),
                store.get('address'),
                store.get('ico'),
                store.get('dic'),
                store.get('email'),
                store.get('hoursWeek'),
                store.get('hoursWeekend'),
                store.get('note'),
            ))
            conn.commit()
            cur.close()
        finally:
            conn.close()

        return jsonify({
            'success': True,
            'message': 'Prodejna uložena',
            'storeId': str(store.get('id'))
        }), 201

    except Exception:
        return internal_error('stores/sync')

@app.route('/api/stores', methods=['GET'])
@require_admin_key
def get_stores():
    """Vrátí všechny prodejny se všemi údaji (PII) – jen pro admin panel."""
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('SELECT * FROM stores ORDER BY created_at DESC')
            rows = cur.fetchall()
            cur.close()
        finally:
            conn.close()

        stores = [
            {
                'id': r['id'],
                'name': r['name'],
                'chain': r['chain'],
                'manager': r['manager'],
                'phone': r['phone'],
                'address': r['address'],
                'ico': r['ico'],
                'dic': r['dic'],
                'email': r['email'],
                'hoursWeek': r['hours_week'],
                'hoursWeekend': r['hours_weekend'],
                'note': r['note'],
            }
            for r in rows
        ]

        return jsonify({
            'success': True,
            'count': len(stores),
            'stores': stores
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/stores/public', methods=['GET'])
def get_stores_public():
    """Vrátí prodejny bez PII (jméno/řetězec/GPS/město) – appky prodejen."""
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('SELECT id, name, chain, lat, lon, city FROM stores ORDER BY created_at DESC')
            rows = cur.fetchall()
            cur.close()
        finally:
            conn.close()

        stores = [
            {
                'id': r['id'],
                'name': r['name'],
                'chain': r['chain'],
                'lat': r['lat'],
                'lon': r['lon'],
                'city': r['city'],
            }
            for r in rows
        ]

        return jsonify({
            'success': True,
            'count': len(stores),
            'stores': stores
        }), 200

    except Exception:
        return internal_error('stores/public')

@app.route('/api/reports/monthly', methods=['GET'])
@require_admin_key
def monthly_report():
    """
    Měsíční report pro síť – podklady pro vyplacení komisí.
    
    Query params:
        network: Název sítě (Provector, MO Partner)
        year: Rok (2026)
        month: Měsíc (1-12)
    
    Vrací:
    {
        "network": "Provector",
        "period": "Červen 2026",
        "total_purchase_value": 450000,
        "commission_rate": 0.05,
        "commission_amount": 22500,
        "stores": [
            {
                "store_name": "Coopmark HCM",
                "orders_count": 15,
                "total_purchase": 150000,
                "commission": 7500
            }
        ]
    }
    """
    try:
        network = request.args.get('network')
        year = int(request.args.get('year', datetime.now().year))
        month = int(request.args.get('month', datetime.now().month))
        
        if not network:
            return jsonify({'error': 'Chybí network parameter'}), 400
        
        if network not in COMMISSION_RATES:
            return jsonify({'error': f'Síť {network} není v databázi'}), 404
        
        # Načíst objednávky za období
        orders = load_orders()
        
        # Filtrovat podle sítě a měsíce
        from_date = f"{year}-{month:02d}-01"
        next_month = month + 1 if month < 12 else 1
        next_year = year if month < 12 else year + 1
        to_date = f"{next_year}-{next_month:02d}-01"
        
        network_orders = [
            o for o in orders
            if network in o.get('storeName', '') and
               from_date <= o.get('date', '')[:10] < to_date
        ]
        
        # Agregovat po obchodech
        stores_data = defaultdict(lambda: {'orders': 0, 'purchase_total': 0})
        
        for order in network_orders:
            store_name = order.get('storeName')
            stores_data[store_name]['orders'] += 1
            stores_data[store_name]['purchase_total'] += order.get('nc', 0)
        
        # Celkem pro síť
        total_purchase = sum(s['purchase_total'] for s in stores_data.values())
        commission_rate = COMMISSION_RATES.get(network, 0)
        total_commission = total_purchase * commission_rate
        
        # Formát měsíce
        months_cz = [
            'Leden', 'Únor', 'Březen', 'Duben', 'Květen', 'Červen',
            'Červenec', 'Srpen', 'Září', 'Říjen', 'Listopad', 'Prosinec'
        ]
        period = f"{months_cz[month-1]} {year}"
        
        return jsonify({
            'success': True,
            'network': network,
            'period': period,
            'total_purchase_value': round(total_purchase, 2),
            'commission_rate': commission_rate,
            'commission_amount': round(total_commission, 2),
            'stores_count': len(stores_data),
            'total_orders': len(network_orders),
            'stores': [
                {
                    'store_name': store_name,
                    'orders_count': data['orders'],
                    'total_purchase': round(data['purchase_total'], 2),
                    'commission': round(data['purchase_total'] * commission_rate, 2)
                }
                for store_name, data in sorted(stores_data.items(), 
                                               key=lambda x: x[1]['purchase_total'], 
                                               reverse=True)
            ]
        }), 200
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/reports/monthly/export', methods=['GET'])
@require_admin_key
def export_monthly_report():
    """
    Exportovat měsíční report jako PDF/CSV pro emailing sítím.
    Vyžaduje: ReportLab (PDF) nebo csv modul
    """
    try:
        import csv
        from io import StringIO
        
        network = request.args.get('network')
        year = int(request.args.get('year', datetime.now().year))
        month = int(request.args.get('month', datetime.now().month))
        
        # Načíst report
        report = monthly_report().json
        
        # Generovat CSV
        output = StringIO()
        writer = csv.writer(output)
        
        writer.writerow(['A-GROSS SOS', 'Měsíční report'])
        writer.writerow(['Síť:', network])
        writer.writerow(['Období:', report['period']])
        writer.writerow([])
        writer.writerow(['SHRNUTÍ'])
        writer.writerow(['Počet obchodů:', report['stores_count']])
        writer.writerow(['Počet objednávek:', report['total_orders']])
        writer.writerow(['Nákupní ceny celkem:', f"{report['total_purchase_value']} VND"])
        writer.writerow(['Sazba provize:', f"{report['commission_rate']*100}%"])
        writer.writerow(['Provize celkem:', f"{report['commission_amount']} VND"])
        writer.writerow([])
        writer.writerow(['DETAILNĚ PO OBCHODECH'])
        writer.writerow(['Obchod', 'Objednávky', 'Nákup', 'Provize'])
        
        for store in report['stores']:
            writer.writerow([
                store['store_name'],
                store['orders_count'],
                store['total_purchase'],
                store['commission']
            ])
        
        csv_data = output.getvalue()
        
        return jsonify({
            'success': True,
            'csv': csv_data
        }), 200
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/catalogs/sync', methods=['GET'])
def sync_catalog():
    """
    Stažení aktualizovaného katalogu (ceny, nové produkty).
    Vrací JSON seznam produktů ve formátu pro aplikaci.
    """
    try:
        # Načíst aktuální ceník
        ceník_soubor = 'cenik_produkty.json'
        
        if os.path.exists(ceník_soubor):
            with open(ceník_soubor, 'r', encoding='utf-8') as f:
                products = json.load(f)
        else:
            # Default catalog
            products = []
        
        return jsonify({
            'success': True,
            'count': len(products),
            'products': products,
            'updated_at': datetime.now().isoformat()
        }), 200
        
    except Exception:
        return internal_error('catalogs/sync')

@app.route('/api/notifications', methods=['POST'])
@require_admin_key
def create_notification():
    try:
        data = request.json
        text = data.get('text', '').strip()
        if not text:
            return jsonify({'error': 'Chybí text'}), 400
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("UPDATE notifications SET active = false")
            cur.execute("INSERT INTO notifications (text, active) VALUES (%s, true)", (text,))
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True, 'message': 'Oznámení uloženo'}), 201
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/notifications/active', methods=['GET'])
def get_active_notification():
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("SELECT text FROM notifications WHERE active = true ORDER BY created_at DESC LIMIT 1")
            row = cur.fetchone()
            cur.close()
        finally:
            conn.close()
        if row:
            return jsonify({'success': True, 'text': row['text']}), 200
        return jsonify({'success': True, 'text': None}), 200
    except Exception:
        return internal_error('notifications/active')

@app.route('/api/notifications/clear', methods=['POST'])
@require_admin_key
def clear_notification():
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("UPDATE notifications SET active = false")
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True, 'message': 'Oznámení smazáno'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def haversine_km(lat1, lon1, lat2, lon2):
    """Vzdálenost mezi dvěma GPS body v km (Haversine)."""
    import math
    R = 6371
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = math.sin(d_lat/2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon/2)**2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))

@app.route('/api/stores/check-exclusivity', methods=['POST'])
@require_store_key
def check_exclusivity():
    """
    Zkontroluje GPS exkluzivitu pro novou prodejnu.

    Pravidla:
    - Obce do 3 000 obyvatel: max. 1 prodejna (kontrola stejné obce dle názvu)
    - Města nad 3 000 obyvatel: min. 800 m mezi prodejnami

    JSON vstup:
    {
        "lat": 49.6778,
        "lon": 18.3461,
        "city": "Třinec",
        "population": 35000,
        "store_id": "optional-id-if-editing"
    }

    Odpověď:
    {
        "allowed": true/false,
        "warning": "text varování nebo null",
        "conflicts": [{"store_name": "...", "distance_m": 450}]
    }
    """
    try:
        data = request.json
        lat = float(data.get('lat', 0))
        lon = float(data.get('lon', 0))
        population = int(data.get('population', 0))
        city = (data.get('city') or '').strip().lower()
        exclude_id = str(data.get('store_id') or '')

        if not lat or not lon:
            return jsonify({'allowed': True, 'warning': 'GPS nedostupné – exkluzivita nekontrolována', 'conflicts': []}), 200

        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('SELECT id, name, chain, lat, lon, city FROM stores WHERE lat IS NOT NULL AND lon IS NOT NULL')
            existing = cur.fetchall()
            cur.close()
        finally:
            conn.close()

        conflicts = []
        for s in existing:
            if str(s['id']) == exclude_id:
                continue
            if s['lat'] is None or s['lon'] is None:
                continue
            dist_km = haversine_km(lat, lon, float(s['lat']), float(s['lon']))
            dist_m = dist_km * 1000

            if population < 3000:
                # Malá obec: kontrola stejné obce
                s_city = (s['city'] or '').strip().lower()
                if s_city and city and s_city == city:
                    conflicts.append({'store_name': s['name'], 'distance_m': round(dist_m), 'reason': 'same_village'})
            else:
                # Město: min. 800 m
                if dist_m < 800:
                    conflicts.append({'store_name': s['name'], 'distance_m': round(dist_m), 'reason': 'too_close'})

        if conflicts:
            if population < 3000:
                msg = "Informace: V teto obci jiz mame jednu prodejnu ({}). Neni to prekazka — rozhodnuti je na vas.".format(conflicts[0]['store_name'])
            else:
                c = conflicts[0]
                msg = "Informace: V okoli {} m je jiz prodejna {}. Neni to prekazka — rozhodnuti je na vas.".format(c['distance_m'], c['store_name'])
            return jsonify({'allowed': True, 'warning': msg, 'conflicts': conflicts, 'message': msg}), 200

        return jsonify({'allowed': True, 'warning': None, 'conflicts': [], 'message': None}), 200

    except Exception:
        return internal_error('stores/check-exclusivity')

@app.route('/api/stores/<store_id>', methods=['DELETE'])
@require_admin_key
def delete_store(store_id):
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('DELETE FROM stores WHERE id = %s', (store_id,))
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True, 'message': 'Prodejna smazána'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/registrations', methods=['POST'])
def create_registration():
    try:
        data = request.json
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS registrations (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    ico TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    is_vietnamese BOOLEAN DEFAULT FALSE,
                    pin TEXT,
                    approved BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)
            cur.execute("""
                INSERT INTO registrations (name, ico, phone, is_vietnamese)
                VALUES (%s, %s, %s, %s)
            """, (data['name'], data['ico'], data['phone'],
                  data.get('isVietnamese', False)))
            conn.commit()
            cur.close()
        finally:
            conn.close()

        try:
            is_viet = data.get('isVietnamese', False)
            viet_label = ' 🇻🇳 VIETNAMSKÁ PRODEJNA' if is_viet else ''

            msg = MIMEMultipart()
            msg['Subject'] = f"A-GROSS SOS – nová žádost o přístup: {data['name']}"
            msg['From'] = 'objednavky@a-gross.cz'
            msg['To'] = 'objednavky@a-gross.cz, litvin@a-gross.cz'

            body = f"""Nová žádost o přístup do A-GROSS SOS{viet_label}

Název prodejny: {data['name']}
IČO: {data['ico']}
Telefon: {data['phone']}
Datum: {data.get('timestamp', 'neuvedeno')}

Pro schválení otevřete admin panel:
https://standa0262.github.io/agross-sos/AGROSS_SOS_ADMIN.html

Po schválení odešlete PIN přes WhatsApp na: {data['phone']}
"""
            msg.attach(MIMEText(body, 'plain', 'utf-8'))

            with smtplib.SMTP('smtp.a-gross.cz', 587) as server:
                server.starttls()
                server.login(
                    os.environ.get('SMTP_USER', 'objednavky@a-gross.cz'),
                    os.environ.get('SMTP_PASS', '')
                )
                server.send_message(msg)
        except Exception as mail_err:
            print(f'Email notifikace selhal: {mail_err}')

        return jsonify({'success': True}), 201
    except Exception:
        return internal_error('registrations')

@app.route('/api/registrations/verify', methods=['POST'])
def verify_registration():
    try:
        parsed = parse_name_pin_body()
        if parsed is None:
            return jsonify({'success': False, 'error': 'Neplatný požadavek.'}), 400
        _, name, pin = parsed

        if not check_rate_limit(name):
            return jsonify({'success': False, 'error': 'Příliš mnoho pokusů, zkuste to znovu za pár minut.'}), 429

        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT id FROM registrations
                WHERE pin = %s AND name = %s AND approved = TRUE
            """, (pin, name))
            row = cur.fetchone()
            cur.close()
        finally:
            conn.close()
        if row:
            # Appka si po přihlášení zakládá lokální záznam ve `stores` (kvůli
            # storeId pro odeslání objednávky, viz submitPinLogin() v
            # A_GROSS_SOS.html) - bez tohohle by ho založila jen minimální
            # {name, chain, id: Date.now()}, s JINÝM id než skutečný
            # server-side profil (např. "jednotaostroh-658") a prázdnými
            # manager/phone/address/ico/dic/email poli. To vedlo k prázdnému
            # formuláři "Upravit prodejnu" a riziku duplicitního řádku ve
            # `stores` při uložení (stejné jméno, jiné id) - viz
            # find_store_by_registration_name / resolve_authoritative_store.
            store_row = find_store_by_registration_name(name)
            store = _store_row_to_dict(store_row) if store_row else None
            return jsonify({'success': True, 'store': store}), 200
        record_failed_attempt(name)
        return jsonify({'success': False}), 200
    except Exception:
        return internal_error('registrations/verify')


def validate_new_pin(old_pin, new_pin):
    """Vrátí českou chybovou hlášku pro neplatný nový PIN, jinak None."""
    # [0-9], ne \d - \d v Pythonu přijímá i celošířkové/arabské číslice.
    if not re.fullmatch(r'[0-9]{4,8}', new_pin):
        return 'Nový PIN musí mít 4 až 8 číslic.'
    if new_pin == old_pin:
        return 'Nový PIN musí být jiný než současný.'
    if len(set(new_pin)) == 1 or new_pin in ('1234', '4321'):
        return 'Nový PIN je příliš snadno uhodnutelný, zvolte jiný.'
    return None


@app.route('/api/registrations/change-pin', methods=['POST'])
def change_pin():
    """
    Změna PINu samotnou prodejnou (admin panel má vlastní "Změnit PIN" přes
    /api/registrations/approve - ten slouží jako reset zapomenutého PINu).
    Ověření stejné jako /api/registrations/verify (jméno+PIN, sdílí i rate
    limiting). PIN (starý ani nový) se nikdy neloguje ani neposílá e-mailem.

    Vstup: { "name": "...", "pin": "1234", "newPin": "5678" }
    Odpověď (úspěch):      { "success": true }, 200
    Odpověď (špatný PIN):  { "success": false }, 401 - bez prozrazení, zda jméno existuje
    Odpověď (neplatný nový PIN): { "success": false, "error": "..." }, 400
    """
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'success': False, 'error': 'Neplatný požadavek.'}), 400
        fields = (data.get('name'), data.get('pin'), data.get('newPin'))
        if not all(isinstance(v, str) for v in fields):
            return jsonify({'success': False, 'error': 'Neplatný požadavek.'}), 400
        name, pin, new_pin = (v.strip() for v in fields)

        if not name or not pin:
            return jsonify({'success': False, 'error': 'Chybí název prodejny nebo současný PIN.'}), 400
        # Validace nového PINu před rate limitem - nic neprozrazuje a překlep
        # v novém PINu tak prodejně neubírá pokusy.
        error = validate_new_pin(pin, new_pin)
        if error:
            return jsonify({'success': False, 'error': error}), 400

        if not check_rate_limit(name):
            return jsonify({'success': False, 'error': 'Příliš mnoho pokusů, zkuste to znovu za pár minut.'}), 429

        # Ověření starého PINu i zápis nového JEDNÍM příkazem - mezi ověřením
        # a zápisem se nic nemůže změnit.
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE registrations SET pin = %s
                WHERE name = %s AND pin = %s AND approved = TRUE
                RETURNING id
            """, (new_pin, name, pin))
            row = cur.fetchone()
            conn.commit()
            cur.close()
        finally:
            conn.close()

        if not row:
            record_failed_attempt(name)
            return jsonify({'success': False}), 401
        return jsonify({'success': True}), 200
    except Exception:
        return internal_error('registrations/change-pin')


def find_store_by_registration_name(name):
    """
    Dohledá záznam ve `stores` podle jména z registrace (case-insensitive
    shoda) - viz get_packaging_for_registration a resolve_authoritative_store
    níž pro vysvětlení kompromisu (registrations síť/store vůbec needeviduje).
    Vrací dict se všemi sloupci `stores` (SELECT *), nebo None.
    """
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute('SELECT * FROM stores WHERE LOWER(name) = LOWER(%s) LIMIT 1', (name,))
        row = cur.fetchone()
        cur.close()
    finally:
        conn.close()
    return row


def _store_row_to_dict(row):
    """Převede DB řádek `stores` (RealDictRow) na camelCase dict pro frontend - stejný tvar jako get_stores()."""
    return {
        'id': row['id'],
        'name': row['name'],
        'chain': row['chain'],
        'manager': row['manager'],
        'phone': row['phone'],
        'address': row['address'],
        'ico': row['ico'],
        'dic': row['dic'],
        'email': row['email'],
        'hoursWeek': row['hours_week'],
        'hoursWeekend': row['hours_weekend'],
        'note': row['note'],
    }


def get_packaging_for_registration(name):
    """
    Dohledá typ balení pro přihlášenou prodejnu podle jejího jména z registrace.

    POZOR - řešení kompromisu: tabulka `registrations` (jméno+PIN, přihlašovací
    údaje) síť vůbec neeviduje - appka ji při odeslání žádosti o přístup
    neposílá a nikde se needituje ani v admin panelu. Jediné místo, kde je síť
    (chain) uložená, je tabulka `stores` (vyplní se, až majitel založí profil
    prodejny v appce). Proto zkoušíme dohledat prodejnu se stejným názvem
    (case-insensitive) a použít její chain.

    Když se prodejna se stejným jménem v `stores` nenajde (typicky: přihlásil
    se, ale profil prodejny ještě nevyplnil), vrátí se výchozí krabička
    (None) - stejné chování jako appka bez ?sit= parametru.

    Robustnější dlouhodobé řešení by bylo přidat sloupec chain přímo do
    registrations (vyplňovaný adminem při schvalování) - to by ale znamenalo
    i úpravu admin panelu, což jsem v rámci tohoto zadání neimplementoval.
    """
    row = find_store_by_registration_name(name)
    return get_packaging_for_chain(row['chain'] if row else None)


def resolve_authoritative_store(name, client_store_id, client_store_name):
    """
    Server-side dohledání "pravé" prodejny pro objednávku (sync_order) -
    stejná fuzzy shoda jména jako get_packaging_for_registration, NE
    storeId/storeName, které pošle appka (to jde snadno podvrhnout, protože
    STORE_APP_KEY je veřejný - viz komentář u sync_order).

    Když se podle jména žádná prodejna v `stores` nenajde (typicky:
    přihlášený, ale profil prodejny ještě nevyplnil), spadneme zpět na
    storeId/storeName z požadavku - je to kompromis, ne ideální stav, ale
    bez něj by appka přestala fungovat pro legitimní prodejny bez
    vyplněného profilu. V tomhle fallbacku packaging defaultuje na
    krabičku (žádný ověřený zdroj chain) - stejné chování jako appka bez
    ?sit= parametru.

    Vrací (store_id, store_name, chain).
    """
    row = find_store_by_registration_name(name)
    if row:
        store_name = (row['chain'] + ' – ' + row['name']) if row['chain'] else row['name']
        return str(row['id']), store_name, row['chain']
    return client_store_id, client_store_name, None


@app.route('/api/catalog/prices', methods=['POST'])
def catalog_prices():
    """
    Vrátí nákupní ceny (NC) katalogu pro přihlášenou prodejnu - appka je
    dřív držela natvrdo v A_GROSS_SOS.html, kde je viděl kdokoli přes
    "zobrazit zdroj stránky" i bez přihlášení. Ověření stejné jako
    /api/registrations/verify (jméno+PIN, sdílí i rate limiting).

    Vstup: { "name": "...", "pin": "1234" }
    Odpověď (úspěch): { "success": true, "prices": {"S276921": 37.44, ...} }
    Odpověď (chyba):  { "success": false }, 401
    """
    try:
        parsed = parse_name_pin_body()
        if parsed is None:
            return jsonify({'success': False, 'error': 'Neplatný požadavek.'}), 400
        _, name, pin = parsed

        if not check_rate_limit(name):
            return jsonify({'success': False, 'error': 'Příliš mnoho pokusů, zkuste to znovu za pár minut.'}), 429

        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT id FROM registrations
                WHERE pin = %s AND name = %s AND approved = TRUE
            """, (pin, name))
            row = cur.fetchone()
            cur.close()
        finally:
            conn.close()

        if not row:
            record_failed_attempt(name)
            return jsonify({'success': False}), 401

        packaging = get_packaging_for_registration(name)
        prices = {
            kod: (p['ncCelofan'] if (packaging == 'celofan' and p['ncCelofan'] is not None) else p['ncKrabicka'])
            for kod, p in PRICE_TABLE.items()
        }

        return jsonify({'success': True, 'prices': prices}), 200
    except Exception:
        return internal_error('catalog/prices')


@app.route('/api/registrations/list', methods=['GET'])
@require_admin_key
def list_registrations():
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT id, name, ico, phone, is_vietnamese,
                       pin, approved, created_at
                FROM registrations
                ORDER BY created_at DESC
            """)
            rows = cur.fetchall()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True, 'registrations': rows}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/registrations/approve', methods=['POST'])
@require_admin_key
def approve_registration():
    try:
        data = request.json
        reg_id = data.get('id')
        pin = data.get('pin', '').strip()
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE registrations
                SET approved = TRUE, pin = %s
                WHERE id = %s
            """, (pin, reg_id))
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/registrations/update', methods=['POST'])
@require_admin_key
def update_registration():
    """
    Přejmenování registrace (sloupec name) - analogie /api/stores/update.
    Používá se např. při přečíslování/přejmenování prodejen po hromadném
    importu. POZOR: name musí zůstat shodné s odpovídajícím záznamem ve
    `stores` (viz find_store_by_registration_name) - při přejmenování
    registrace přejmenuj i store profil, jinak appka přestane dohledávat
    síť/packaging podle jména.
    """
    try:
        data = request.json
        reg_id = data.get('id')
        name = data.get('name')
        if not reg_id or not name:
            return jsonify({'error': 'Chybí id nebo name'}), 400
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('UPDATE registrations SET name=%s WHERE id=%s', (name, reg_id))
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/stores/update', methods=['POST'])
@require_admin_key
def update_store():
    try:
        data = request.json
        store_id = data.get('id')
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE stores SET
                  name=%s, chain=%s, manager=%s, phone=%s, address=%s,
                  ico=%s, dic=%s, email=%s, hours_week=%s, hours_weekend=%s, note=%s
                WHERE id=%s
            """, (data.get('name'), data.get('chain'), data.get('manager'), data.get('phone'),
                  data.get('address'), data.get('ico'), data.get('dic'), data.get('email'),
                  data.get('hoursWeek'), data.get('hoursWeekend'),
                  data.get('note'), store_id))
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/registrations/<int:reg_id>', methods=['DELETE'])
@require_admin_key
def delete_registration(reg_id):
    try:
        conn = get_db()
        try:
            cur = conn.cursor()
            cur.execute('DELETE FROM registrations WHERE id=%s', (reg_id,))
            conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({'success': True}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ═════════════════════════════════════════════════════════════════════
# HEALTH CHECK
# ═════════════════════════════════════════════════════════════════════

@app.route('/health', methods=['GET'])
def health_check():
    return jsonify({'status': 'ok', 'timestamp': datetime.now().isoformat()}), 200

def _deployed_commit():
    """Prvních 7 znaků nasazeného commitu (Render nastavuje RENDER_GIT_COMMIT),
    jen hex znaky; mimo Render None."""
    sha = re.sub(r'[^0-9a-fA-F]', '', os.environ.get('RENDER_GIT_COMMIT') or '')[:7]
    return sha or None


@app.route('/api/health', methods=['GET'])
def api_health_check():
    return jsonify({'status': 'ok', 'timestamp': datetime.now().isoformat(),
                    'commit': _deployed_commit()}), 200

# ═════════════════════════════════════════════════════════════════════
# MAIN
# ═════════════════════════════════════════════════════════════════════

if __name__ == '__main__':
    print("🚀 A-GROSS SOS Admin Backend")
    print("📍 http://localhost:5000")
    print("📊 Měsíční report: GET /api/reports/monthly?network=Provector&year=2026&month=6")
    print("📧 Export: GET /api/reports/monthly/export?network=Provector")
    print()
    
    app.run(
        host='0.0.0.0',
        port=5000,
        debug=False,
        use_reloader=False
    )
