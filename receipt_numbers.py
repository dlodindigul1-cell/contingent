"""நூலக ரசீது எண்கள் — பாப்-அப் பதிவு (பல்வகை 'G' / காலக் கடப்பு தனி 'L').
ஒவ்வொரு நூலகத்திற்கும் தனி வரிசை; ஒரு புத்தகத்தில் 100 ரசீதுகள்."""
import datetime as dt
import json

# (படிவப் புலம், ரொக்கப் பதிவேட்டு இனம், library_receipts நெடுவரிசை)
HEADS = [('deposit', 'காப்புத் தொகை', 'security_amount'), ('subscription', 'சந்தாத் தொகை', 'annual_amount'),
         ('lateFee', 'காலதாமதக் கட்டணம்', 'late_fee'), ('bookFine', 'நூல் விலைப் பிடித்தம்', 'book_fine'),
         ('oldPaperSale', 'பழைய பத்திரிக்கை விற்பனை', 'newspaper_amount'), ('oldBookSale', 'பழைய நூல்கள் விற்பனை', 'old_book_sale'),
         ('patron', 'புரவலர் தொகை', 'patron'), ('chiefPatron', 'பெரும்புரவலர் தொகை', 'chief_patron'),
         ('donor', 'கொடையாளர் தொகை', 'donor'), ('otherIncome', 'இதர வரவுகள்', 'other_income')]
CASH_NAME = {k: n for k, n, _ in HEADS}
MAX_RECEIPTS = 200


def next_no(rows, series):
    """rows: [{series, first_no, last_no}] → அடுத்த எண்; புதிய புத்தகத்தின் தொடக்க எண் தேவையெனில் None."""
    used = set()
    for r in rows:
        if r['series'] == series:
            used.update(range(r['first_no'], r['last_no'] + 1))
    for book in sorted({(n - 1) // 100 for n in used}):
        low = min(n for n in used if (n - 1) // 100 == book)
        for n in range(low, (book + 1) * 100 + 1):
            if n not in used:
                return n
    return None


def check_receipts(raw, existing, today, free=False):
    """பாப்-அப் ரசீதுகளைச் சரிபார்த்து [{series,no,date,heads}] தரும். existing: ஏற்கனவே உள்ள ரசீதுகள்.
    free=True (சோதனை நூலகம்): தொடர் எண் / நாள் வரிசை கட்டாயமில்லை; ஒரே எண் மீண்டும் மட்டும் கூடாது."""
    if not isinstance(raw, list) or not raw:
        raise ValueError('ரசீதுப் பதிவுகளைச் செய்யவும்.')
    if len(raw) > MAX_RECEIPTS:
        raise ValueError(f'ஒரே முறையில் {MAX_RECEIPTS} ரசீதுகள் வரை மட்டுமே.')
    rows = [dict(r) for r in existing]
    out = []
    for x in raw:
        try:
            series, no, date = str(x['series']), int(x['no']), dt.date.fromisoformat(str(x['date']))
            heads = {}
            for k, v in x['heads'].items():
                if k not in CASH_NAME or float(v) != int(float(v)) or not 0 < int(float(v)) < 10 ** 7:
                    raise ValueError
                heads[k] = int(float(v))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            raise ValueError('ரசீது எண், நாள், இனம், தொகை ஆகியவற்றைச் சரியாக நிரப்பவும்.')
        if series not in ('G', 'L') or not heads or no <= 0:
            raise ValueError('ரசீது விவரம் சரியாக இல்லை.')
        if series == 'L' and set(heads) != {'lateFee'}:
            raise ValueError('காலக் கடப்புக் கட்டணத் தனி ரசீதில் வேறு இனம் சேர்க்க முடியாது.')
        if date > today:
            raise ValueError('ரசீது நாள் இன்றைய நாளுக்குப் பின் இருக்கக் கூடாது.')
        expected = None if free else next_no(rows, series)
        if expected is not None and no != expected:
            raise ValueError(f'அடுத்த ரசீது எண் {expected} ஆக இருக்க வேண்டும் (உள்ளிட்டது {no}).')
        if any(r['series'] == series and r['first_no'] <= no <= r['last_no'] for r in rows):
            raise ValueError(f'ரசீது எண் {no} ஏற்கனவே பதிவாகியுள்ளது.')
        book = (no - 1) // 100
        for r in ([] if free else rows):
            if r['series'] != series or (r['first_no'] - 1) // 100 != book:
                continue
            if (r['last_no'] < no and date < r['rdate']) or (r['first_no'] > no and date > r['rdate']):
                raise ValueError(f'ரசீது {no}-இன் நாள், முன் / பின் ரசீதுகளின் நாள் வரிசையுடன் பொருந்தவில்லை.')
        rows.append({'series': series, 'first_no': no, 'last_no': no, 'rdate': date})
        out.append({'series': series, 'no': no, 'date': date, 'heads': heads})
    return out


def totals(receipts):
    t = {k: 0 for k, _, _ in HEADS}
    for r in receipts:
        for k, v in r['heads'].items():
            t[k] += v
    return t


def load_rows(cur, lib):
    cur.execute('SELECT series,first_no,last_no,rdate FROM cash_receipts WHERE library_name=%s', (lib,))
    return [dict(zip(('series', 'first_no', 'last_no', 'rdate'), r)) for r in cur.fetchall()]


def insert_receipts(cur, lib, month, receipt_id, entry_id, receipts):
    for r in receipts:
        heads = {CASH_NAME[k]: v for k, v in r['heads'].items()}
        cur.execute('INSERT INTO cash_receipts (library_name,month_year,rdate,first_no,last_no,heads,series,receipt_id,entry_id) '
                    'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (lib, month, r['date'], r['no'], r['no'], json.dumps(heads, ensure_ascii=False), r['series'], receipt_id, entry_id))
