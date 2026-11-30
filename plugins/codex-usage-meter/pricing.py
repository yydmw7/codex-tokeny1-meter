"""Public Codex USD reference rates, speed rules and the ECB USD/CNY cross rate."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from http.client import HTTPException
import json
import math
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import threading
import time
from urllib.request import Request, urlopen
from xml.etree import ElementTree


RATE_URL = 'https://help.openai.com/en/articles/20001415-chatgpt-rate-card-enterprise-token-based-pricing'
SPEED_URL = 'https://learn.chatgpt.com/docs/pricing.md'
FX_URL = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml'
DAY = 86400
NUMBER = r'(?:0|[1-9]\d{0,7})(?:\.\d{1,12})?'


def model_key(value):
    return re.sub(r'[\s‐‑–]+', '-', value.strip().lower()) if isinstance(value, str) else ''


class _Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.section = self.tag = None
        self.parts = []
        self.tables = {}
        self.row = []

    def handle_starttag(self, tag, attrs):
        if tag in ('h1', 'h2', 'h3', 'h4', 'th', 'td'):
            self.tag, self.parts = tag, []
        elif tag == 'br' and self.tag:
            self.parts.append(' ')
        elif tag == 'tr':
            self.row = []

    def handle_data(self, data):
        if self.tag:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == self.tag:
            value = ' '.join(''.join(self.parts).split())
            if tag in ('th', 'td'):
                self.row.append(value)
            else:
                self.section = value.casefold()
            self.tag = None
        elif tag == 'tr' and self.section and self.row:
            self.tables.setdefault(self.section, []).append(self.row)


def parse_prices(source):
    article = _Article()
    article.feed(source)
    rows = article.tables.get('chatgpt work and codex models', [])
    if not rows or [cell.casefold() for cell in rows[0]] != ['model', 'input', 'cached input', 'output']:
        raise ValueError('Unrecognized Codex USD table')
    prose = ' '.join(re.sub('<[^>]+>', ' ', source).lower().split())
    if not re.search(r'per (?:1 million|1m) (?:input|tokens)', prose) or 'no long-context multiplier applies' not in prose:
        raise ValueError('Unrecognized Codex pricing units or context rules')
    models = {}
    for row in rows[1:]:
        if len(row) != 4 or not all(re.fullmatch(r'\$' + NUMBER, cell) for cell in row[1:]):
            continue
        name = re.sub(r'[\s*†‡]+$', '', row[0])
        names = [name]
        if name.startswith('Daybreak ') and '(' in name:
            names = re.findall(r'GPT-[\d.]+ (?:Sol|Cyber)', name)
        for key in map(model_key, names):
            values = [cell[1:] for cell in row[1:]]
            if key in models and models[key] != values:
                raise ValueError('Conflicting Codex prices')
            models[key] = values
    if not models:
        raise ValueError('Empty Codex USD table')
    # Older models have an extra Fast rule in the USD article itself.
    fast = {}
    for row in article.tables.get('additional fees and multipliers', []):
        if len(row) == 2 and 'fast and ultrafast' in row[0].lower():
            for family, value in re.findall(r'(GPT-[\d.]+):\s*(' + NUMBER + r')[×x] Standard rate in Fast mode', row[1], re.I):
                fast.update({key: value for key in models if key.startswith(model_key(family) + '-')})
    return dict(models=models, fast=fast)


def _pacific_midnight(value):
    # At midnight on the US transition Sundays the clock still uses the previous offset.
    march = date(value.year, 3, 8)
    november = date(value.year, 11, 1)
    start = march + timedelta(days=(6-march.weekday()) % 7)
    end = november + timedelta(days=(6-november.weekday()) % 7)
    offset = -7 if start < value <= end else -8
    return int(datetime(value.year, value.month, value.day, tzinfo=timezone(timedelta(hours=offset))).timestamp())


def parse_speeds(source):
    match = re.search(r'^## Speed multipliers\s*$(.*?)(?=^## |\Z)', source, re.M | re.S)
    if not match or 'no separate cache-write charge' not in source.lower():
        raise ValueError('Unrecognized Codex speed or cache-write rules')
    section = match[1]
    promotion = re.search(r'cost\s+(' + NUMBER + r')x the Standard rate\s+through\s+\w+ \d+, \d{4}\. Both cost\s+('
                          + NUMBER + r')x starting (\w+ \d+, \d{4}) \(Pacific time\)', section)
    tiers = {}
    current = None
    payg = None
    for line in section.splitlines():
        line = line.strip()
        if line in ('Fast', 'Ultrafast'):
            current, payg = line.lower(), None
        elif current and line.startswith('|'):
            cells = [cell.strip() for cell in line.strip('|').split('|')]
            if cells[0] == 'Model':
                payg = cells.index('Credits / PAYG') if 'Credits / PAYG' in cells else None
                continue
            if payg is None or len(cells) <= payg:
                continue
            cell = cells[payg]
            if re.fullmatch(NUMBER + 'x', cell):
                rule = [cell[:-1]]
            elif promotion and re.fullmatch(NUMBER + r'x\\?\*\s*/\s*' + NUMBER + 'x', cell):
                rates = re.findall('(' + NUMBER + ')x', cell)
                if rates != list(promotion.groups()[:2]):
                    continue
                cutoff = datetime.strptime(promotion[3], '%B %d, %Y').date()
                rule = [rates[0], _pacific_midnight(cutoff), rates[1]]
            else:
                continue
            for name in re.split(r'<br\s*/?>', cells[0], flags=re.I):
                tiers.setdefault(model_key(name), {})[current] = rule
    if not tiers:
        raise ValueError('Empty speed table')
    return tiers


def parse_fx(source):
    root = ElementTree.fromstring(source)
    series = next(node for node in root.iter() if 'time' in node.attrib)
    as_of = date.fromisoformat(series.attrib['time'])
    rates = {node.get('currency'): node.get('rate') for node in series}
    if not all(re.fullmatch(NUMBER, rates.get(k) or '') and Decimal(rates[k]) > 0 for k in ('CNY', 'USD')):
        raise ValueError('Incomplete ECB fixing')
    return dict(date=as_of.isoformat(), usd=rates['USD'], cny=rates['CNY'])


SOURCES = {'prices': (RATE_URL, parse_prices), 'speeds': (SPEED_URL, parse_speeds), 'fx': (FX_URL, parse_fx)}


def _fetch(url):
    req = Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html,text/markdown,application/xml,*/*'})
    with urlopen(req, timeout=7) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError('Public rate document too large')
    return raw.decode('utf-8-sig')


def _valid_entry(key, entry):
    if not isinstance(entry, dict) or not isinstance(entry.get('checked'), (float, int)) or not math.isfinite(entry['checked']):
        return False
    def number(s):
        return isinstance(s, str) and re.fullmatch(NUMBER, s) is not None
    data = entry.get('data')
    if not isinstance(data, dict) or not data:
        return False
    if key == 'prices':
        models, fast = data.get('models'), data.get('fast')
        return (isinstance(models, dict) and bool(models) and all(isinstance(v, list) and len(v) == 3 and all(map(number, v)) for v in models.values())
                and isinstance(fast, dict) and all(map(number, fast.values())))
    if key == 'speeds':
        return all(isinstance(tiers, dict) and all(isinstance(rule, list) and len(rule) in (1, 3)
                   and number(rule[0]) and (len(rule) == 1 or (type(rule[1]) is int and number(rule[2])))
                   for rule in tiers.values()) for tiers in data.values())
    try:
        date.fromisoformat(data['date'])
        return all(number(data.get(k)) and Decimal(data[k]) > 0 for k in ('usd', 'cny'))
    except (TypeError, KeyError, ValueError):
        return False


class PriceCatalog:
    """Publish immutable snapshots. All HTTP and cache writes run off the HUD thread."""
    def __init__(self, folder, fetch=_fetch):
        self.path = Path(folder) / 'codex-public-prices-v1.json'
        self.fetch = fetch
        self.state = ({}, frozenset())
        try:
            saved = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(saved, dict):
                self.state = ({k: v for k, v in saved.items() if k in SOURCES and _valid_entry(k, v)}, frozenset())
        except (OSError, ValueError):
            pass
        self.busy = False
        self.active_model = ''
        self.seen_models = set()
        self.pending = set()
        self.last_attempt = {}

    def refresh(self, models, current, now=None):
        now = time.time() if now is None else now
        if models - self.seen_models or (current and current != self.active_model):
            self.pending.update(('prices', 'speeds'))
            self.seen_models.update(models)
        self.active_model = current
        if self.busy:
            return
        data, failed = self.state
        due = []
        unknown = models - data.get('prices', {}).get('data', {}).get('models', {}).keys()
        for key in SOURCES:
            age = now - data.get(key, {}).get('checked', 0)
            forced = key in self.pending
            retry = key in failed
            ttl = 3600 if unknown and key != 'fx' else DAY
            if (key not in data or forced or retry or age < 0 or age >= ttl) and now - self.last_attempt.get(key, float('-inf')) >= (300 if retry else 15):
                due.append(key)
        if due:
            self.pending.difference_update(due)
            self.busy = True
            self.last_attempt.update(dict.fromkeys(due, now))
            threading.Thread(target=self._update, args=(due, now), daemon=True).start()

    def _update(self, due, now):
        data, failed = self.state
        data, failed = data.copy(), set(failed)
        try:
            for key in due:
                url, parser = SOURCES[key]
                try:
                    entry = dict(checked=now, data=parser(self.fetch(url)))
                    if not _valid_entry(key, entry):
                        raise ValueError('Invalid price data')
                except (OSError, HTTPException, ValueError, LookupError, StopIteration, ElementTree.ParseError):
                    failed.add(key)
                    continue
                data[key] = entry
                failed.discard(key)
            if data:
                tmp = None
                try:
                    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, delete=False) as stream:
                        tmp = Path(stream.name)
                        json.dump(data, stream)
                    tmp.replace(self.path)
                except OSError:
                    pass
                finally:
                    if tmp is not None and tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
            self.state = (data, frozenset(failed))
        finally:
            self.busy = False
