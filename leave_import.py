"""LEAVE_ENTRY Excel -> staff_leave_records (பணியாளர் வாரியான விடுப்புப் பதிவுகள்) ஏற்றம்.

Excel நெடுவரிசைகள் (முதல் வரி தலைப்பு):
  A நூலகர் எண் (தினக்கூலிக்கு நூலகப் பெயர் / ஏதோ ஓர் எண்)   B பெயர் ('தினக்கூலி' எனில் தினக்கூலி)
  C தேதி   D வகை (CL/RL/ML/EL/P)   E தேர்வு (FULL/FN/AN)   F நாட்கள்   G PERIOD KEY (பயன்படாது)
  H நூலகம் பெயர்   I நூலக வகை

* பழைய வரலாற்றுத் தரவு என்பதால் இன்றைய விதிகள் (தற்செயல் 12, அனுமதி மாதம் 2 ...) சரிபார்க்கப்படாது.
* ஒரு நாளுக்கு ஒரு பதிவு. ஏற்கனவே உள்ள அதே பதிவு (பணியாளர் + தேதி + வகை + பகுதி) மீண்டும் சேர்க்கப்படாது —
  அதனால் ஒரே கோப்பை மீண்டும் ஏற்றினாலும் இரட்டிப்பாகாது.
"""
import datetime as dt
import io
import re

import db
import importer

TYPE_MAP = {'CL': 'casual', 'RL': 'religious', 'ML': 'medical', 'EL': 'earned', 'P': 'permission'}
PART_OK = ('FULL', 'FN', 'AN')
PERM_KIND = {'FN': 'start', 'AN': 'end'}      # அனுமதி: FN = பணி துவங்கும் போது, AN = பணி முடியும்போது


def _rows(raw):
    """xlsx எனில் 'LEAVE_ENTRY' தாளை (இல்லையெனில் முதல் தாளை) படிக்கும்; CSV-யும் சரி. திரும்புவது: [(வரி எண், [கலங்கள்])]"""
    if raw[:2] == b'PK':
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise ValueError('Excel கோப்பைப் படிக்க முடியவில்லை — .xlsx வடிவில் சேமித்து மீண்டும் முயலவும்')
        ws = wb['LEAVE_ENTRY'] if 'LEAVE_ENTRY' in wb.sheetnames else wb.worksheets[0]
        out = []
        for n, r in enumerate(ws.iter_rows(values_only=True), 1):
            if n == 1:
                continue
            out.append((n, [importer._xl_val(c) for c in r]))
        return out
    return [(n, r) for n, r in enumerate(importer.read_rows(raw, skip=0), 1) if n > 1]


def parse(raw):
    """கோப்பை சுத்தம் செய்து (records, skipped, stats) திருப்பும்; DB தேவையில்லை."""
    recs, skipped, seen = [], [], set()
    for n, r in _rows(raw):
        c = lambda i: importer.cell(r, i)
        if not any(c(i) for i in range(0, 9)):
            continue
        a, b, dstr, code, part = c(0), c(1), c(2), c(3).upper(), c(4).upper()
        lib_h = c(7) if c(7) and not c(7).startswith('#') else ''
        d = importer.parse_date(dstr) if dstr else None
        if not d:
            skipped.append(f'வரி {n}: தேதி புரியவில்லை ({dstr or "காலி"})'); continue
        if code not in TYPE_MAP:
            skipped.append(f'வரி {n}: விடுப்பு வகை புரியவில்லை ({code or "காலி"})'); continue
        if part not in PART_OK:
            skipped.append(f'வரி {n}: தேர்வு (FULL/FN/AN) புரியவில்லை ({part or "காலி"})'); continue
        daily = (b == 'தினக்கூலி')
        if daily:
            lib = lib_h or (a if not a.isdigit() else '')
            if not lib:
                skipped.append(f'வரி {n}: தினக்கூலி — நூலகப் பெயர் தெரியவில்லை'); continue
            key_who = ('D', lib)
        else:
            if not a.isdigit():
                skipped.append(f'வரி {n}: நூலகர் எண் இல்லை ({a or "காலி"}, {b})'); continue
            key_who = ('S', a)
        days = {'FULL': 1.0, 'FN': 0.5, 'AN': 0.5}[part]
        if code == 'P':
            days = 0.0
        elif code != 'CL' and part != 'FULL':
            part = 'FULL'; days = 1.0                    # ML/EL/RL ஒரு நாள் முழுவதும்
        sig = (key_who, d, code, part)
        if sig in seen:
            skipped.append(f'வரி {n}: கோப்பிலேயே நகல் ({b} {d:%d/%m/%Y} {code} {part})'); continue
        seen.add(sig)
        recs.append({'row': n, 'who': key_who, 'name': b, 'lib': lib_h, 'date': d, 'code': code, 'part': part, 'days': days})
    return recs, skipped


def do_leave_records(raw, dry=False):
    recs, skipped = parse(raw)
    if not recs:
        raise ValueError('ஏற்றக்கூடிய வரிகள் இல்லை.')
    # பணியாளர் பொருத்தம்
    staff = db.fetch_all("SELECT s.id, s.staff_no, s.is_daily_wage, s.seq, s.active, l.name AS lib FROM library_staff s "
                         "JOIN libraries l ON l.id = s.library_id")
    perm, daily = {}, {}
    for s in staff:
        if s['is_daily_wage']:
            if s['seq'] == 1:
                daily[s['lib']] = s['id']
        else:
            perm.setdefault(str(s['staff_no']), []).append(s)
    todo, unmatched = [], {}
    for x in recs:
        kind, k = x['who']
        sid = None
        if kind == 'D':
            sid = daily.get(k)
            if not sid:
                unmatched[f'தினக்கூலிப் பணியாளர் இல்லை: {k}'] = unmatched.get(f'தினக்கூலிப் பணியாளர் இல்லை: {k}', 0) + 1
                continue
        else:
            cands = perm.get(k, [])
            if len(cands) > 1 and x['lib']:
                cands = [s for s in cands if s['lib'] == x['lib']] or cands
            if len(cands) != 1:
                label = f"நூலகர் எண் {k} ({x['name']})" + (' — பணியாளர் பட்டியலில் இல்லை' if not cands else ' — ஒன்றுக்கு மேற்பட்ட நூலகங்களில் உள்ளது')
                unmatched[label] = unmatched.get(label, 0) + 1
                continue
            sid = cands[0]['id']
        x['sid'] = sid
        todo.append(x)
    for label, n in unmatched.items():
        skipped.append(f'{label}: {n} வரிகள் தவிர்க்கப்பட்டன')

    # ஏற்கனவே உள்ள பதிவுகள் (நகலைத் தவிர்க்க)
    existing = set()
    if todo:
        lo, hi = min(x['date'] for x in todo), max(x['date'] for x in todo)
        for r in db.fetch_all("SELECT staff_id, leave_type, start_date, end_date, day_part, perm_kind FROM staff_leave_records "
                              "WHERE start_date <= %s AND end_date >= %s", (hi, lo)):
            d = r['start_date']
            while d <= r['end_date']:
                existing.add((r['staff_id'], d, r['leave_type'], r['day_part'] or r['perm_kind']))
                d += dt.timedelta(days=1)
    rows, dup = [], 0
    for x in todo:
        lt = TYPE_MAP[x['code']]
        pk = PERM_KIND.get(x['part']) if lt == 'permission' else None
        sig = (x['sid'], x['date'], lt, x['part'] if lt != 'permission' else pk)
        if sig in existing:
            dup += 1; continue
        rows.append((x['sid'], lt, x['date'], x['date'], x['days'], None if lt == 'permission' else x['part'], pk, ''))
    if not dry and rows:
        from psycopg2.extras import execute_values

        def f(conn):
            with conn.cursor() as cur:
                execute_values(cur, "INSERT INTO staff_leave_records (staff_id, leave_type, start_date, end_date, days, day_part, perm_kind, perm_slot) VALUES %s",
                               rows, page_size=500)
        db.run(f)
    after = sum(1 for x in todo if x['date'] > dt.date(2026, 11, 29))
    head = 'சோதனை மட்டும் (எதுவும் சேமிக்கப்படவில்லை): ' if dry else ''
    msg = (f"{head}கோப்பில் {len(recs) + sum(1 for s in skipped if 'நகல்' in s)} வரிகள்; "
           f"{'ஏற்றப்படும்' if dry else 'ஏற்றப்பட்டவை'}: {len(rows)}; ஏற்கனவே இருந்ததால் தவிர்த்தவை: {dup}.")
    if after:
        msg += f" (இதில் 29/11/2026-க்குப் பிந்தைய தேதிகள்: {after})"
    return {'done': len(rows), 'skipped': skipped, 'message': msg}


# ---------------------------------------------------------------- பழைய ஏற்றத்தை நீக்க
def delete_range(kind, frm=None, to=None, month=None, confirm=False):
    """kind='records': staff_leave_records-ல் தொடக்க தேதி frm..to உள்ளவை.
       kind='monthly': staff_leave_monthly-ல் month (MM/YYYY — காலம் முடியும் மாதம்) உள்ளவை.
       confirm=False எனில் எண்ணிக்கை மட்டும்."""
    if kind == 'records':
        a, b = dt.date.fromisoformat(frm), dt.date.fromisoformat(to)
        if b < a:
            raise ValueError('“வரை” தேதி “முதல்” தேதிக்கு முன் இருக்கக் கூடாது.')
        n = db.fetch_one('SELECT COUNT(*) AS n FROM staff_leave_records WHERE start_date BETWEEN %s AND %s', (a, b))['n']
        if confirm and n:
            db.execute('DELETE FROM staff_leave_records WHERE start_date BETWEEN %s AND %s', (a, b))
        return n, f'{a:%d/%m/%Y} முதல் {b:%d/%m/%Y} வரை'
    if kind == 'monthly':
        if not re.fullmatch(r'(0[1-9]|1[0-2])/\d{4}', str(month or '')):
            raise ValueError('மாதம் MM/YYYY வடிவில் இருக்க வேண்டும்.')
        n = db.fetch_one('SELECT COUNT(*) AS n FROM staff_leave_monthly WHERE month_year = %s', (month,))['n']
        if confirm and n:
            db.execute('DELETE FROM staff_leave_monthly WHERE month_year = %s', (month,))
        return n, f'மாதம் {month}'
    raise ValueError('தெரியாத வகை.')
