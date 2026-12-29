"""Independent library-receipts module. Existing contingent routes are untouched."""
import json
import calendar, datetime as dt, io, re, hmac, os
from decimal import Decimal, InvalidOperation
from flask import Blueprint, current_app, jsonify, request, session, render_template, redirect
import db
import receipt_numbers
from common import in_active_fy

receipts = Blueprint('receipts', __name__)
PDF_PASSWORD = os.environ.get('RECEIPTS_PDF_PASSWORD', 'EKQ002866')
RESET_PASSWORD = os.environ.get('RECEIPTS_RESET_PASSWORD', 'Dlodgl@789')
EXCLUDED = ('REPAYMENT CREDIT', 'SWEEP TRANSFER', 'SWEEP', 'CLOSURE PROCEEDS')


def _admin(): return bool(session.get('admin'))
def _librarian(): return bool(session.get('librarian'))
def _valid_month(value):
    value = str(value or '').strip()
    if not re.fullmatch(r'(0[1-9]|1[0-2])/\d{4}', value):
        raise ValueError('மாதத்தை MM/YYYY வடிவில் குறிப்பிடவும். உதா: 06/2026')
    return value

def _money(v):
    try:
        n=Decimal(str(v or '0').replace(',','').strip())
        if not n.is_finite() or n < 0: raise ValueError()
        return n.quantize(Decimal('0.01'))
    except Exception: raise ValueError('தொகை சரியாக இல்லை.')


def _split_upi(particulars):
    """'UPI/CR/630249538322/BABU V/SBIN/babukalai66@oks/U' -> ('630249538322','BABU V-babukalai66@oks').
    பெயர் + UPI ID (வங்கிக் குறியீடு நீக்கப்படும்); UPI ID இல்லையெனில் பெயர் மட்டும்."""
    m=re.match(r'\s*UPI/CR/(\d+)(?:/(.*))?',str(particulars or ''),re.I)
    if not m: return '',''
    parts=[re.sub(r'\s+',' ',x).strip() for x in (m.group(2) or '').split('/')]
    name=parts[0] if parts else ''
    vpa=parts[2] if len(parts)>2 else ''
    return m.group(1),'-'.join(x for x in (name,vpa) if x)

def _month_key(m): return m[3:]+m[:2]

@receipts.get('/receipts')
def page():
    if _admin(): return render_template('receipts_admin.html')
    if _librarian(): return redirect('/')
    return ('உள்நுழைவு தேவை', 401)

@receipts.get('/receipts/reports')
def reports_page():
    """வரவின அறிக்கைகள் — தனிப் பக்கம் (Admin மட்டும்)."""
    if not _admin(): return ('உள்நுழைவு தேவை — Admin ஆகப் புகுபதிவு செய்யவும்', 401)
    return render_template('receipts_reports.html')

@receipts.get('/receipts/admin/months')
def admin_months():
    """மாதத் தேர்வுப் பட்டியல் மட்டும் (தரவு இல்லை) — பக்கம் திறக்கும்போது தானாகத் தரவு ஏற்றாமல் இருக்க."""
    if not _admin(): return jsonify(success=False),403
    months=[r['month_year'] for r in db.fetch_all("SELECT DISTINCT month_year FROM (SELECT month_year FROM receipt_bank_transactions UNION SELECT month_year FROM library_receipts) x")]
    months=sorted([m for m in months if m and len(m)==7],key=_month_key,reverse=True)
    return jsonify(success=True,months=months)

@receipts.post('/receipts/admin/upload')
def upload_statement():
    if not _admin(): return jsonify(success=False,message='Admin அனுமதி தேவை'),403
    f=request.files.get('statement')
    if not f or not f.filename.lower().endswith('.pdf'):
        return jsonify(success=False,message='PDF பாஸ்புத்தகத்தைத் தேர்ந்தெடுக்கவும்.'),400
    try:
        from pypdf import PdfReader
        reader=PdfReader(io.BytesIO(f.read()))
        if reader.is_encrypted and not reader.decrypt(PDF_PASSWORD):
            return jsonify(success=False,message='PDF கடவுச்சொல் மூலம் திறக்க முடியவில்லை.'),400
        text='\n'.join(p.extract_text() or '' for p in reader.pages)
    except Exception as e:
        current_app.logger.exception('Bank PDF parse')
        return jsonify(success=False,message='PDF வாசிக்க முடியவில்லை: '+str(e)),400
    try:
        month = _valid_month(request.form.get('month'))
    except ValueError as e:
        return jsonify(success=False,message=str(e)),400
    rows=[]
    # Statement rows: date + particulars + optional cheque no + withdrawal + deposit + balance.
    for line in text.splitlines():
        up=line.upper()
        if any(x in up for x in EXCLUDED): continue
        if 'UPI/CR/' not in up: continue
        m=re.search(r'(\d{2}-[A-Za-z]{3}-\d{4}).*?(UPI/CR/\d+(?:/.*?)?)\s+(\d[\d,]*\.\d{2})\s+(\d[\d,]*\.\d{2})\s*CR',line,re.I)
        if not m: continue
        date_s,particulars,a,b=m.groups()
        # "UPI/CR/627901018885/ANANTHAK/SBIN/..." -> எண்: 627901018885, பெயர்: ANANTHAK
        upi,payer=_split_upi(particulars)
        if not upi: continue
        # Deposit is the amount which increases the balance; statement's last two numbers are deposit and balance.
        try: amount=Decimal(a.replace(',',''))
        except InvalidOperation: continue
        rows.append((date_s,upi,payer,amount))
    if not rows:
        return jsonify(success=False,message='UPI/CR வரிகள் தானாகப் பிரிக்கப்படவில்லை. PDF உரை அமைப்பைச் சரிபார்க்கவும்.'),422
    def save(conn):
        with conn.cursor() as c:
            c.execute("INSERT INTO receipt_statement_batches(month_year,filename,uploaded_by) VALUES(%s,%s,%s) RETURNING id",(month,f.filename,session.get('admin_user','Admin')))
            bid=c.fetchone()[0]
            for date_s,upi,payer,amount in rows:
                c.execute("INSERT INTO receipt_bank_transactions(batch_id,month_year,transaction_date,upi_number,payer_name,amount,status) VALUES(%s,%s,to_date(%s,'DD-Mon-YYYY'),%s,%s,%s,'available') ON CONFLICT(upi_number) DO UPDATE SET payer_name=EXCLUDED.payer_name WHERE receipt_bank_transactions.payer_name IS DISTINCT FROM EXCLUDED.payer_name",(bid,month,date_s,upi,payer,amount))
    db.run(save)
    return jsonify(success=True,month=month,inserted=len(rows),message=f'{month} மாதத்திற்கான UPI பரிவர்த்தனைகள் ஏற்றப்பட்டன. பொருந்தாத வரிகளை Admin சரிபார்க்க வேண்டும்.')

@receipts.post('/receipts/admin/reset-month')
def reset_month():
    """Destructively clear every receipts-module record for one selected month.
    Admin-only and protected by a separate confirmation password.
    Keeps the audit trail of the reset itself.
    """
    if not _admin():
        return jsonify(success=False, message='Admin அனுமதி தேவை'), 403
    j = request.get_json(silent=True) or {}
    try:
        month = _valid_month(j.get('month'))
    except ValueError as e:
        return jsonify(success=False, message=str(e)), 400
    supplied = str(j.get('password') or '')
    if not hmac.compare_digest(supplied, RESET_PASSWORD):
        return jsonify(success=False, message='கடவுச்சொல் தவறானது.'), 403
    def clear_month(conn):
        with conn.cursor() as c:
            # Delete only the selected month from the new receipts module.
            c.execute('DELETE FROM receipt_bank_transactions WHERE month_year=%s', (month,))
            deleted_transactions = c.rowcount
            c.execute('DELETE FROM library_receipts WHERE month_year=%s', (month,))
            deleted_receipts = c.rowcount
            c.execute('DELETE FROM receipt_statement_batches WHERE month_year=%s', (month,))
            deleted_batches = c.rowcount
            c.execute("INSERT INTO receipt_admin_audit(transaction_id,action,reason,admin_name) VALUES(NULL,'reset_month',%s,%s)",
                      (f'{month} மாதத்தின் அனைத்து வரவு/UPI/பாஸ்புத்தக பதிவுகளும் அழிக்கப்பட்டன. Tx={deleted_transactions}, Receipts={deleted_receipts}, Batches={deleted_batches}', session.get('admin_user','Admin')))
            return deleted_transactions, deleted_receipts, deleted_batches
    try:
        tx_count, receipt_count, batch_count = db.run(clear_month)
    except Exception as e:
        current_app.logger.exception('Receipt month reset failed')
        return jsonify(success=False, message='அழிக்கும் நடவடிக்கை தோல்வியடைந்தது.'), 500
    return jsonify(success=True, month=month, deleted_transactions=tx_count,
                   deleted_receipts=receipt_count, deleted_batches=batch_count,
                   message=f'{month} மாதத்திற்கான வரவு, UPI மற்றும் பாஸ்புத்தகப் பதிவுகள் அழிக்கப்பட்டன. Audit பதிவு பாதுகாக்கப்பட்டுள்ளது.')


@receipts.get('/receipts/admin/transactions')
def admin_transactions():
    if not _admin(): return jsonify(success=False),403
    month=(request.args.get('month') or '').strip()
    where=" WHERE month_year=%s" if month else ""
    rows=db.fetch_all("SELECT id,month_year,to_char(transaction_date,'DD/MM/YYYY') transaction_date,upi_number,payer_name,amount,status,library_name FROM receipt_bank_transactions"+where+" ORDER BY transaction_date, id",(month,) if month else None)
    total=sum((r['amount'] for r in rows), Decimal('0'))
    return jsonify(rows=[dict(r) for r in rows], total=float(total), total_words=_rupees_words(total))


@receipts.get('/receipts/admin/dashboard')
def dashboard():
    """இடது: தேர்ந்த மாதத்தில் இதுவரை வரவு பதிவு செய்யாத நூலகங்கள்; வலது: எந்த நூலகமும் பதிவு செய்யாத UPI எண்கள்."""
    if not _admin(): return jsonify(success=False),403
    months=[r['month_year'] for r in db.fetch_all("SELECT DISTINCT month_year FROM (SELECT month_year FROM receipt_bank_transactions UNION SELECT month_year FROM library_receipts) x")]
    months.sort(key=_month_key,reverse=True)
    month=(request.args.get('month') or '').strip() or (months[0] if months else '')
    libs=db.fetch_all("SELECT name,lib_type FROM libraries WHERE NOT is_test AND (inactive_from IS NULL OR inactive_from > to_date('01/' || %s, 'DD/MM/YYYY')) ORDER BY id",(month or '01/2000',))
    done={r['library_name'] for r in db.fetch_all("SELECT library_name FROM library_receipts WHERE month_year=%s",(month,))}
    not_reg=[dict(l) for l in libs if l['name'] not in done]
    upis=db.fetch_all("SELECT id,to_char(transaction_date,'DD/MM/YYYY') transaction_date,upi_number,payer_name,amount FROM receipt_bank_transactions WHERE month_year=%s AND status='available' ORDER BY transaction_date,id",(month,))
    out=[]
    for r in upis:
        r=dict(r); n,nm=_split_upi(r['upi_number'])
        if n: r['upi_number']=n; r['payer_name']=r.get('payer_name') or nm  # பழைய பதிவுகளுக்கும் எண் மட்டும்
        out.append(r)
    return jsonify(success=True,month=month,months=months,total_libraries=len(libs),registered_count=len(libs)-len(not_reg),
                   not_registered_libraries=not_reg,unregistered_upis=out)

@receipts.get('/receipts/libraries')
def receipt_libraries():
    if not (_admin() or _librarian()): return jsonify(success=False),403
    rows=db.fetch_all('SELECT name,lib_type FROM libraries WHERE (inactive_from IS NULL OR inactive_from > CURRENT_DATE) AND NOT is_office AND (NOT is_test OR %s) ORDER BY id',(bool(session.get('tester')),))
    return jsonify(rows=[dict(r) for r in rows])

@receipts.get('/receipts/available')
def available_transactions():
    if not _librarian(): return jsonify(success=False),403
    month=request.args.get('month','')
    rows=db.fetch_all("SELECT id,to_char(transaction_date,'DD/MM/YYYY') transaction_date,upi_number,payer_name,amount FROM receipt_bank_transactions WHERE month_year=%s AND status='available' AND uploaded_at >= now()-interval '5 days' ORDER BY transaction_date,id",(month,))
    return jsonify(rows=[dict(r) for r in rows])

_PENDING_SQL = ("SELECT r.*, COALESCE(json_agg(json_build_object('upi',t.upi_number,'amount',t.amount,'date',t.transaction_date)) "
                "FILTER(WHERE t.id IS NOT NULL),'[]') transactions FROM library_receipts r "
                "LEFT JOIN receipt_bank_transactions t ON t.receipt_id=r.id WHERE {where} "
                "AND NOT EXISTS (SELECT 1 FROM libraries l WHERE l.name=r.library_name AND l.inactive_from IS NOT NULL "
                "AND l.inactive_from <= to_date('01/' || r.month_year, 'DD/MM/YYYY')) GROUP BY r.id ORDER BY {order}")

@receipts.get('/receipts/admin/pending')
def pending():
    """நிலுவையில் உள்ள (ஒப்புதல் அளிக்கப்படாத) பதிவுகள் மட்டும்."""
    if not _admin(): return jsonify(success=False),403
    month=(request.args.get('month') or '').strip()
    where="r.status='pending'"+(" AND r.month_year=%s" if month else "")
    rows=db.fetch_all(_PENDING_SQL.format(where=where,order="r.created_at DESC"),(month,) if month else None)
    return jsonify(rows=[dict(r) for r in rows])

@receipts.get('/receipts/admin/approved')
def approved_list():
    """ஒப்புதல் பெற்ற பதிவுகள் (மாதம் / நூலகப் பெயர் வடிகட்டி; அதிகபட்சம் 600)."""
    if not _admin(): return jsonify(success=False),403
    month=(request.args.get('month') or '').strip(); q=(request.args.get('q') or '').strip()
    months=[m['month_year'] for m in db.fetch_all("SELECT DISTINCT month_year FROM library_receipts WHERE status='approved'")]
    months=sorted([m for m in months if m and len(m)==7],key=lambda m:(m[3:],m[:2]),reverse=True)
    cond,args=["r.status='approved'"],[]
    if month: cond.append("r.month_year=%s"); args.append(month)
    if q: cond.append("r.library_name ILIKE %s"); args.append('%'+q+'%')
    sql=_PENDING_SQL.format(where=" AND ".join(cond),order="r.library_name")+" LIMIT 600"
    rows=db.fetch_all(sql,tuple(args))
    return jsonify(months=months,rows=[dict(r) for r in rows],limited=len(rows)>=600)

@receipts.post('/receipts/admin/approve/<int:rid>')
def approve(rid):
    if not _admin(): return jsonify(success=False),403
    n=db.execute("UPDATE library_receipts SET status='approved',approved_by=%s,approved_at=now() WHERE id=%s AND status='pending'",(session.get('admin_user','Admin'),rid))
    if not n:return jsonify(success=False,message='நிலுவைப் பதிவு கிடைக்கவில்லை.'),404
    db.execute("UPDATE receipt_bank_transactions SET status='used' WHERE receipt_id=%s",(rid,))
    return jsonify(success=True,message='ஒப்புதல் வழங்கப்பட்டது.')

@receipts.post('/receipts/admin/delete-receipt/<int:rid>')
def delete_receipt(rid):
    """ஒரு நூலகத்தின் ஒரு மாத வரவினப் பதிவை மட்டும் அழித்தல். UPI எண்கள் அழியாது; மீண்டும் பதிவு செய்யக் கிடைக்கும்."""
    if not _admin(): return jsonify(success=False,message='Admin அனுமதி தேவை'),403
    reason=str((request.get_json(silent=True) or {}).get('reason') or '').strip()
    if not reason: return jsonify(success=False,message='நீக்கக் காரணம் அவசியம்.'),400
    def work(conn):
        with conn.cursor() as c:
            c.execute('SELECT library_name,month_year,total_amount FROM library_receipts WHERE id=%s FOR UPDATE',(rid,)); row=c.fetchone()
            if not row: raise ValueError('பதிவு கிடைக்கவில்லை.')
            c.execute("SELECT e.id,e.prev FROM receipt_entries e JOIN library_receipts r ON r.id=e.receipt_id "
                      "WHERE r.id=%s AND r.status='pending' ORDER BY e.id DESC LIMIT 1",(rid,))
            last=c.fetchone()
            if last and last[1] and last[1].get('status')=='approved':   # முன்பு ஒப்புதல் பெற்ற பகுதியைக் காக்க
                _undo_entry(c,rid,last[0],last[1])
                _audit(c,'delete_receipt',f'{row[0]} / {row[1]} கடைசிச் செலுத்தல் மட்டும்; காரணம்: {reason}')
                return row[0],row[1]
            c.execute("UPDATE receipt_bank_transactions SET status='available',library_name=NULL,receipt_id=NULL,uploaded_at=now() WHERE receipt_id=%s",(rid,))
            c.execute('DELETE FROM library_receipts WHERE id=%s',(rid,))
            _drop_free_test_upis(c)
            _audit(c,'delete_receipt',f'{row[0]} / {row[1]} ₹{row[2]}; காரணம்: {reason}')
            return row[0],row[1]
    try: lib,month=db.run(work)
    except ValueError as e: return jsonify(success=False,message=str(e)),400
    return jsonify(success=True,message=f'{lib} — {month} வரவினப் பதிவு அழிக்கப்பட்டது.')

@receipts.post('/receipts/admin/purge-test')
def purge_test():
    """சோதனை நூலகத்தின் வரவினம் / ரசீது / ரொக்கப் பதிவேட்டுத் தரவுகளை மட்டும் அழித்தல்."""
    if not _admin(): return jsonify(success=False,message='Admin அனுமதி தேவை'),403
    def work(conn):
        with conn.cursor() as c:
            tests='SELECT name FROM libraries WHERE is_test'
            for tb in ('cash_receipts','cash_entries','cash_opening'):
                c.execute(f'DELETE FROM {tb} WHERE library_name IN ({tests})')
            # முன்பு சோதனையில் பயன்படுத்திய உண்மையான UPI எண்கள் விடுவிக்கப்படும்
            c.execute(f"UPDATE receipt_bank_transactions SET status='available',library_name=NULL,receipt_id=NULL,entry_id=NULL,uploaded_at=now() WHERE library_name IN ({tests})")
            _drop_free_test_upis(c)
            c.execute(f'DELETE FROM library_receipts WHERE library_name IN ({tests})')
            n=c.rowcount
            _audit(c,'purge_test',f'சோதனைப் பதிவுகள் அழிப்பு: {n}')
            return n
    n=db.run(work)
    return jsonify(success=True,message=f'சோதனைப் பதிவுகள் அழிக்கப்பட்டன (வரவினப் பதிவுகள்: {n}).')

@receipts.post('/receipts/admin/delete-transaction/<int:tid>')
def release_transaction(tid):
    if not _admin(): return jsonify(success=False),403
    j=request.get_json(silent=True) or {}; reason=str(j.get('reason') or '').strip()
    if not reason:return jsonify(success=False,message='நீக்கக் காரணம் அவசியம்.'),400
    def work(conn):
        with conn.cursor() as c:
            c.execute('SELECT id,receipt_id FROM receipt_bank_transactions WHERE id=%s FOR UPDATE',(tid,)); row=c.fetchone()
            if not row: raise ValueError('UPI பதிவு கிடைக்கவில்லை.')
            c.execute("DELETE FROM receipt_bank_transactions WHERE id=%s",(tid,))
            if row[1]:
                c.execute('SELECT count(*) FROM receipt_bank_transactions WHERE receipt_id=%s',(row[1],))
                if c.fetchone()[0]==0:c.execute("DELETE FROM library_receipts WHERE id=%s AND status='pending'",(row[1],))
            c.execute("INSERT INTO receipt_admin_audit(transaction_id,action,reason,admin_name) VALUES(%s,'delete_release',%s,%s)",(tid,reason,session.get('admin_user','Admin')))
    try:db.run(work)
    except Exception as e:return jsonify(success=False,message=str(e)),400
    return jsonify(success=True,message='குறிப்பிட்ட UPI பதிவு மட்டும் நீக்கப்பட்டது.')


# ------------------------------------------------------------------
#  நூலகர் வரவினப் பதிவுக் காலம் (Admin அமைப்பது) — வங்கி பாஸ்புத்தகம் ஏற்றிய பின்
# ------------------------------------------------------------------
_IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
def _today(): return dt.datetime.now(_IST).date()
def _dmy(d): return d.strftime('%d/%m/%Y')

MSG_NO_WINDOW = '(இன்னும் வங்கி அறிக்கைகள் பதிவேற்றப்படவில்லை. பதிவேற்றம் செய்யப்பட்ட பின்னர் தான் தாங்கள் வரவினம் பதிவு செய்ய இயலும்)'

def window_info():
    """இன்றைய நிலை: open | upcoming | ended | none  (+ card message, scroll text)."""
    try: rows = db.fetch_all("SELECT month_year,start_date,end_date FROM receipt_entry_windows ORDER BY start_date DESC")
    except Exception: rows = []
    t = _today()
    def pack(r, st):
        a, b, m = _dmy(r['start_date']), _dmy(r['end_date']), r['month_year']
        out = {'state': st, 'month': m, 'start': a, 'end': b}
        if st == 'open':
            out['scroll'] = f'{m} மாத நூலக வரவினங்களை {a} முதல் {b} வரை மட்டுமே பதிவு செய்ய இயலும்.'
            out['message'] = ''
        elif st == 'upcoming':
            out['scroll'] = f'{m} மாத நூலக வரவினப் பதிவு {a} முதல் {b} வரை மட்டுமே செய்ய இயலும்.'
            out['message'] = f'{m} மாத வரவினங்களை {a} முதல் {b} வரை மட்டுமே பதிவு செய்ய இயலும். பதிவு காலம் இன்னும் தொடங்கவில்லை.'
        else:
            out['scroll'] = 'நூலக வரவினப் பதிவுக் காலம் முடிந்துவிட்டது. அடுத்த காலத்தை Admin அறிவித்த பின் பதிவு செய்யலாம்.'
            out['message'] = f'{m} மாத வரவினப் பதிவுக் காலம் ({a} – {b}) முடிந்துவிட்டது. அடுத்த பதிவுக் காலத்தை Admin அறிவித்த பின்னர் பதிவு செய்யலாம்.'
        return out
    for r in rows:
        if r['start_date'] <= t <= r['end_date']: return pack(r, 'open')
    fut = sorted((r for r in rows if r['start_date'] > t), key=lambda r: r['start_date'])
    if fut: return pack(fut[0], 'upcoming')
    if rows: return pack(rows[0], 'ended')
    return {'state': 'none', 'month': '', 'start': '', 'end': '',
            'scroll': 'வங்கி அறிக்கை பதிவேற்றப்பட்டு, Admin தேதி அறிவித்த பின்னரே நூலக வரவினங்களைப் பதிவு செய்ய இயலும்.',
            'message': MSG_NO_WINDOW}

def _window_error(month, w):
    """w = (start_date, end_date) அல்லது None. தவறெனில் செய்தி."""
    if not w: return 'இந்த மாதத்திற்கான வரவினப் பதிவுக் காலம் இன்னும் அறிவிக்கப்படவில்லை (வங்கி அறிக்கை பதிவேற்றம் / Admin தேதி நிலுவை).'
    t = _today()
    if t < w[0] or t > w[1]: return f'{month} மாத வரவினங்களை {_dmy(w[0])} முதல் {_dmy(w[1])} வரை மட்டுமே பதிவு செய்ய இயலும்.'
    return None

@receipts.get('/receipts/window')
def window_public():
    if not (_admin() or _librarian()): return jsonify(success=False),403
    return jsonify(success=True, **window_info())

@receipts.get('/receipts/admin/windows')
def windows_list():
    if not _admin(): return jsonify(success=False),403
    rows = db.fetch_all("SELECT month_year,start_date,end_date FROM receipt_entry_windows")
    rows = sorted(rows, key=lambda r: _month_key(r['month_year']), reverse=True)
    return jsonify(success=True, rows=[{'month': r['month_year'], 'start': r['start_date'].isoformat(), 'end': r['end_date'].isoformat(),
                                        'start_dmy': _dmy(r['start_date']), 'end_dmy': _dmy(r['end_date'])} for r in rows])

@receipts.post('/receipts/admin/window')
def window_save():
    if not _admin(): return jsonify(success=False,message='Admin அனுமதி தேவை'),403
    j = request.get_json(silent=True) or {}
    try:
        month = _valid_month(j.get('month'))
        a = dt.date.fromisoformat(str(j.get('start') or '')); b = dt.date.fromisoformat(str(j.get('end') or ''))
    except ValueError as e:
        return jsonify(success=False,message=str(e) if 'MM/YYYY' in str(e) else 'தேதிகளைச் சரியாகத் தேர்ந்தெடுக்கவும்.'),400
    if b < a: return jsonify(success=False,message='“வரை” தேதி “முதல்” தேதிக்கு முன்னதாக இருக்கக் கூடாது.'),400
    if not db.fetch_one("SELECT 1 FROM receipt_bank_transactions WHERE month_year=%s AND upi_number NOT LIKE 'T%%' LIMIT 1",(month,)):
        return jsonify(success=False,message=f'{month} மாத வங்கி பாஸ்புத்தகம் இன்னும் பதிவேற்றப்படவில்லை. முதலில் பதிவேற்றவும்.'),400
    db.execute("INSERT INTO receipt_entry_windows(month_year,start_date,end_date) VALUES(%s,%s,%s) "
               "ON CONFLICT(month_year) DO UPDATE SET start_date=EXCLUDED.start_date,end_date=EXCLUDED.end_date,set_at=now()",(month,a,b))
    return jsonify(success=True,message=f'{month}: நூலகர் பதிவுக் காலம் {_dmy(a)} முதல் {_dmy(b)} வரை அமைக்கப்பட்டது.')

@receipts.post('/receipts/admin/window/delete')
def window_delete():
    if not _admin(): return jsonify(success=False,message='Admin அனுமதி தேவை'),403
    try: month = _valid_month((request.get_json(silent=True) or {}).get('month'))
    except ValueError as e: return jsonify(success=False,message=str(e)),400
    db.execute("DELETE FROM receipt_entry_windows WHERE month_year=%s",(month,))
    return jsonify(success=True,message=f'{month}: பதிவுக் காலம் நீக்கப்பட்டது.')


# ------------------------------------------------------------------
#  நூலகர் படிவம் (index.html) — RPC செயல்பாடுகள்
# ------------------------------------------------------------------
def _prev_month():
    ist=dt.timezone(dt.timedelta(hours=5,minutes=30))
    t=dt.datetime.now(ist).date().replace(day=1)-dt.timedelta(days=1)
    return f'{t.month:02d}/{t.year}'

def _fail(msg): return {'success':False,'message':msg}

def _can_use(): return _admin() or _librarian()

def _int(v):
    try: n=int(float(v or 0))
    except Exception: raise ValueError('எண் மதிப்பு சரியாக இல்லை.')
    if n<0: raise ValueError('எதிர் மதிப்பு அனுமதிக்கப்படாது.')
    return n

def validatePaymentWithBank(utr, lib=None):
    """UPI எண் -> தேதி + தொகை (நூலகர் 'சரி' என உறுதி செய்ய)."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    utr=re.sub(r'\D','',str(utr or ''))
    if _test_mode(str(lib or '').strip()):
        if not re.fullmatch(r'\d{1,12}',utr): return _fail('UPI எண்ணை உள்ளிடவும் (1 முதல் 12 இலக்கம்).')
        if db.fetch_one("SELECT 1 FROM receipt_bank_transactions WHERE upi_number=%s AND status<>'available'",('T'+utr,)):
            return _fail('இந்த UPI எண் ஏற்கனவே பதிவு செய்யப்பட்டுள்ளது.')
        t=_today()
        return {'success':True,'upi':utr,'amount':float(TEST_AMOUNT),'date':t.isoformat(),'name':'சோதனை','month':f'{t.month:02d}/{t.year}'}
    if not re.fullmatch(r'\d{11,12}',utr): return _fail('சரியான 11 அல்லது 12 இலக்க UPI எண்ணை உள்ளிடவும்.')
    r=db.fetch_one("SELECT id,month_year,to_char(transaction_date,'YYYY-MM-DD') d,amount,payer_name,status,library_name FROM receipt_bank_transactions WHERE upi_number=%s",(utr,))
    if not r: return _fail('இந்த UPI எண் வங்கிப் பாஸ்புத்தகத்தில் கிடைக்கவில்லை. எண்ணைச் சரிபார்க்கவும்; புதிய பாஸ்புத்தகம் Admin ஏற்றிய பின் மீண்டும் முயலவும்.')
    if r['status']!='available':
        return _fail('இந்த UPI எண் ஏற்கனவே பதிவு செய்யப்பட்டுள்ளது.')
    return {'success':True,'upi':utr,'amount':float(r['amount']),'date':r['d'],'name':r['payer_name'] or '','month':r['month_year']}

def getReceiptStockInfo(lib):
    """நூல் இருப்பை முதல் முறையாகப் பதிவு செய்கிறாரா?"""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    r=db.fetch_one("SELECT count(*) c FROM library_receipts WHERE library_name=%s AND book_stock>0",(str(lib or ''),))
    return {'success':True,'first':(r['c']==0)}

def _test_exempt(cur, lib):
    """சோதனை நூலகம் + Admin / சோதனை உள்நுழைவு: கால வரம்பு இல்லை."""
    if _admin(): return True
    if not session.get('tester'): return False
    cur.execute('SELECT is_test FROM libraries WHERE name=%s', (lib,))
    r = cur.fetchone()
    return bool(r and r[0])

TEST_AMOUNT = 1000      # சோதனை நூலகம்: எந்த UPI எண்ணுக்கும்

def _test_mode(lib):
    """Admin / சோதனை உள்நுழைவில் சோதனை நூலகம். இதன் UPI எண்கள் 'T' முன்னொட்டுடன் — உண்மையான எண்களைத் தொடாது."""
    if not (_admin() or session.get('tester')): return False
    return bool(db.fetch_one('SELECT 1 FROM libraries WHERE name=%s AND is_test', (lib,)))

def _drop_free_test_upis(cur):
    cur.execute("DELETE FROM receipt_bank_transactions WHERE upi_number LIKE 'T%%' AND status='available'", ())

def _undo_entry(c, rid, eid, prev):
    """ஒரு செலுத்தலை (entry) மட்டும் நீக்கி முந்தைய நிலையை மீட்டல்."""
    c.execute("UPDATE receipt_bank_transactions SET status='available',library_name=NULL,receipt_id=NULL,entry_id=NULL WHERE entry_id=%s",(eid,))
    if prev is None:
        c.execute('DELETE FROM library_receipts WHERE id=%s',(rid,))
    else:
        c.execute('DELETE FROM receipt_entries WHERE id=%s',(eid,))
        c.execute("SELECT string_agg(quote_ident(column_name),',') FROM information_schema.columns "
                  "WHERE table_schema=current_schema() AND table_name='library_receipts' AND column_name<>'id'")
        cols=c.fetchone()[0]
        c.execute(f'UPDATE library_receipts SET ({cols})=(SELECT {cols} FROM jsonb_populate_record(NULL::library_receipts,%s::jsonb)) WHERE id=%s',
                  (json.dumps(prev),rid))
    _drop_free_test_upis(c)

def _check_window(cur, lib, month):
    if _test_exempt(cur, lib): return
    cur.execute('SELECT start_date,end_date FROM receipt_entry_windows WHERE month_year=%s', (month,))
    werr = _window_error(month, cur.fetchone())
    if werr: raise ValueError(werr)

def saveOrUpdateReceipt(data):
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    data=data or {}
    lib=str(data.get('libraryName') or '').strip()
    mode=str(data.get('mode') or '').strip()
    if mode not in ('income','usage'): return _fail('பதிவு வகையைத் தேர்வு செய்யவும்.')
    try: visitors,issues,usage,stock=_int(data.get('visitors')),_int(data.get('issues')),_int(data.get('usage')),_int(data.get('stock'))
    except ValueError as e: return _fail(str(e))
    utrs=[]
    if mode=='income':
        raw=data.get('utrs') or re.split(r'[,\s]+',str(data.get('utr') or ''))
        utrs=list(dict.fromkeys(re.sub(r'\D','',str(x)) for x in raw if re.sub(r'\D','',str(x))))
        if not utrs: return _fail('UPI எண்ணைச் சரிபார்த்து உறுதி செய்யவும்.')

    test=_test_mode(lib)
    if test: utrs=['T'+u for u in utrs]

    def save(conn):
        with conn.cursor() as c:
            c.execute('SELECT inactive_from FROM libraries WHERE name=%s FOR UPDATE',(lib,))     # ரசீது எண் மோதல் தவிர்க்க
            lrow=c.fetchone()
            if not lrow: raise ValueError('நூலகம் கிடைக்கவில்லை.')
            trs=[]; receipts=[]
            if mode=='income':
                if test:
                    t0=_today()
                    for u in utrs:
                        c.execute("INSERT INTO receipt_bank_transactions(month_year,transaction_date,upi_number,payer_name,amount) VALUES(%s,%s,%s,'சோதனை',%s) "
                                  "ON CONFLICT (upi_number) DO NOTHING",(f'{t0.month:02d}/{t0.year}',t0,u,TEST_AMOUNT))
                c.execute('SELECT id,upi_number,amount,month_year,status,library_name,transaction_date FROM receipt_bank_transactions WHERE upi_number=ANY(%s) FOR UPDATE',(utrs,))
                trs=c.fetchall()
                if len(trs)!=len(utrs): raise ValueError('ஒரு UPI எண் வங்கிப் பாஸ்புத்தகத்தில் இல்லை.')
                months={t[3] for t in trs}
                if len(months)!=1: raise ValueError('வெவ்வேறு மாத UPI எண்களை ஒரே பதிவில் சேர்க்க முடியாது.')
                month=months.pop()
                for t in trs:
                    if t[4]!='available': raise ValueError(f'UPI {t[1]} ஏற்கனவே பதிவு செய்யப்பட்டுள்ளது.')
            else:
                month=_prev_month()
            _check_window(c,lib,month)
            inf=lrow[0]
            if inf and inf<=dt.date(int(month[3:]),int(month[:2]),1): raise ValueError(f'இந்த நூலகம் {inf.strftime("%d/%m/%Y")} முதல் செயல்படவில்லை; {month} மாதத்திற்குப் பதிவு செய்ய இயலாது.')
            c.execute('SELECT to_jsonb(r) FROM library_receipts r WHERE library_name=%s AND month_year=%s FOR UPDATE',(lib,month))
            row=c.fetchone(); old=row[0] if row else None
            if mode=='usage' and old:
                if old['mode']=='income': raise ValueError(f'{month} மாதப் புள்ளி விவரம் ஏற்கனவே பதிவாகியுள்ளது.')
                if old['status']=='approved': raise ValueError(f'{month} மாதப் பதிவு ஏற்கனவே ஒப்புதல் பெற்றுள்ளது. மாற்ற Admin-ஐ அணுகவும்.')

            # புள்ளி விவரம் மாதத்திற்கு ஒருமுறை மட்டும்
            stats=(visitors,issues,usage,stock)
            if mode=='income' and old and (old['book_stock'] or 0)>0:
                stats=(old['visitors'],old['issues'],old['book_usage'],old['book_stock'])
            elif min(stats)<=0:
                raise ValueError('வாசகர், நூலிரவல், நூல்கள் பயன்பாடு, நூல் இருப்பு ஆகியவை 0-ஐ விட அதிகமாக இருக்க வேண்டும்.')

            heads={k:0 for k,_,_ in receipt_numbers.HEADS}
            multiples_ok=False; stat={k:None for k in STAT_COLS}
            if mode=='income':
                receipts=receipt_numbers.check_receipts(data.get('receipts'),receipt_numbers.load_rows(c,lib),_today())
                heads=receipt_numbers.totals(receipts)
                bank=sum((Decimal(str(t[2])) for t in trs),Decimal('0'))
                total=sum(heads.values())
                if bank!=Decimal(total): raise ValueError(f'தொகை பொருந்தவில்லை. UPI மொத்தம் ₹{bank}; ரசீதுகளின் மொத்தம் ₹{total}.')
                batch={'security_amount':heads['deposit'],'patron':heads['patron'],'chief_patron':heads['chiefPatron'],'donor':heads['donor']}
                merr=_multiples_error(lib,heads['deposit'],heads['patron'],heads['chiefPatron'],heads['donor'],subscription=heads['subscription'])
                if merr:
                    if not _admin(): raise ValueError(merr)
                    multiples_ok=True
                    viol=_violating_keys(lib,heads['deposit'],heads['patron'],heads['chiefPatron'],heads['donor'])
                    try: stat=_stat_counts(data.get('statCounts'),viol)
                    except ValueError as e:
                        raise _NeedStats(str(e),[{'key':k,'label':STAT_LABELS[k],'amount':batch[k]} for k in viol])
                if old:                                        # Admin நிர்ணயித்த எண்ணிக்கை இருந்தால் கூட்டுத்தொகை
                    units=dict(_rates(),security_amount=_lib_fee(lib))
                    for k,col in STAT_COLS.items():
                        if old.get(col) is None and stat[k] is None: continue
                        def count(v,amt):
                            if v is not None: return Decimal(str(v))
                            return Decimal(str(amt or 0))/units[k] if units[k] else Decimal(0)
                        stat[k]=(count(old.get(col),old.get(k))+count(stat[k],batch[k])).quantize(Decimal('0.01'))

            keep=old if (old and old['mode']=='income') else {}
            amounts={col:Decimal(str(keep.get(col) or 0))+heads[k] for k,_,col in receipt_numbers.HEADS}
            pdates=[t[6] for t in trs]
            if keep.get('payment_date'): pdates.append(dt.date.fromisoformat(keep['payment_date']))
            fields=dict(amounts,total_amount=sum(amounts.values()),mode=mode,payment_date=min(pdates) if pdates else None,
                        visitors=stats[0],issues=stats[1],book_usage=stats[2],book_stock=stats[3],
                        multiples_ok=multiples_ok or bool(keep.get('multiples_ok')),
                        status='pending',approved_by=None,approved_at=None)
            fields.update({STAT_COLS[k]:stat[k] for k in STAT_COLS})
            if keep.get('payment_dates'):
                fields['payment_dates']=','.join([keep['payment_dates']]+[t[6].isoformat() for t in trs])
            names=list(fields)
            if old:
                rid=old['id']; action='updated'
                c.execute('UPDATE library_receipts SET '+','.join(n+'=%s' for n in names)+' WHERE id=%s',[fields[n] for n in names]+[rid])
            else:
                rid=None; action='saved'
                names+=['library_name','month_year','created_by']
                fields.update(library_name=lib,month_year=month,created_by=session.get('librarian_email','Librarian'))
                c.execute('INSERT INTO library_receipts('+','.join(names)+') VALUES('+','.join(['%s']*len(names))+') RETURNING id',[fields[n] for n in names])
                rid=c.fetchone()[0]
            if mode=='income':
                c.execute('INSERT INTO receipt_entries(receipt_id,prev) VALUES(%s,%s) RETURNING id',(rid,json.dumps(old) if old else None))
                eid=c.fetchone()[0]
                receipt_numbers.insert_receipts(c,lib,month,rid,eid,receipts)
                for t in trs:
                    c.execute("UPDATE receipt_bank_transactions SET status='reserved',library_name=%s,receipt_id=%s,entry_id=%s WHERE id=%s",(lib,rid,eid,t[0]))
            return rid,month,action,sum(heads.values())
    try: rid,month,action,total=db.run(save)
    except _NeedStats as e: return {'success':False,'message':str(e),'needStats':e.need}
    except ValueError as e: return _fail(str(e))
    except Exception:
        current_app.logger.exception('saveOrUpdateReceipt')
        return _fail('சேமிக்க முடியவில்லை. மீண்டும் முயலவும்.')
    return {'success':True,'row':rid,'month':month,'total':total,'action':action}


class _NeedStats(Exception):
    def __init__(self, msg, need):
        super().__init__(msg); self.need = need


def getReceiptNumberInfo(lib, month=''):
    """பாப்-அப்புக்கு: ஏற்கனவே உள்ள ரசீது எண்கள், இம்மாதப் பதிவு, புள்ளி விவரம் பதிவானதா."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    lib=str(lib or '').strip(); month=str(month or '').strip()
    rows=db.fetch_all("SELECT c.id,c.series,c.first_no,c.last_no,to_char(c.rdate,'YYYY-MM-DD') AS date,c.month_year,c.heads,c.entry_id,COALESCE(r.status='pending',FALSE) AS editable "
        "FROM cash_receipts c LEFT JOIN library_receipts r ON r.id=c.receipt_id WHERE c.library_name=%s ORDER BY c.series,c.first_no",(lib,))
    rec=db.fetch_one('SELECT id,status,book_stock,total_amount FROM library_receipts WHERE library_name=%s AND month_year=%s',(lib,month))
    last=db.fetch_one("""SELECT e.id,r.month_year,
        (SELECT string_agg(CASE WHEN c.series='L' THEN 'கா.க. ' ELSE '' END || c.first_no, ', ' ORDER BY c.series,c.first_no) FROM cash_receipts c WHERE c.entry_id=e.id) numbers,
        (SELECT COALESCE(sum(amount),0) FROM receipt_bank_transactions t WHERE t.entry_id=e.id) amount
        FROM receipt_entries e JOIN library_receipts r ON r.id=e.receipt_id
        WHERE r.library_name=%s AND r.status='pending' ORDER BY e.id DESC LIMIT 1""",(lib,))
    return {'success':True,'today':_today().isoformat(),'rate':_sub_rate(lib),'free':_test_mode(lib),'fee':float(_lib_fee(lib)),
            'receipts':[dict(r,keys={HEAD_KEY[n]:float(v) for n,v in r['heads'].items() if n in HEAD_KEY}) for r in rows],
            'units':{k:float(v) for k,v in zip(('patron','chiefPatron','donor'),(_rates()[x] for x in ('patron','chief_patron','donor')))},'hasStats':bool(rec and rec['book_stock']>0),
            'status':rec['status'] if rec else '','total':float(rec['total_amount']) if rec else 0,
            'undo':{'month':last['month_year'],'numbers':last['numbers'],'amount':float(last['amount'])} if last else None}


def undoReceiptEntry(lib, month):
    """நிலுவையில் உள்ள கடைசிப் பதிவை (UPI + ரசீதுகள்) ரத்து செய்தல்; அதே எண்கள் மீண்டும் கிடைக்கும்."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    lib=str(lib or '').strip(); month=str(month or '').strip()
    def work(conn):
        with conn.cursor() as c:
            c.execute('SELECT 1 FROM libraries WHERE name=%s FOR UPDATE',(lib,))
            c.execute('SELECT id,status FROM library_receipts WHERE library_name=%s AND month_year=%s FOR UPDATE',(lib,month))
            rec=c.fetchone()
            if not rec or rec[1]!='pending': raise ValueError('ரத்து செய்ய நிலுவைப் பதிவு இல்லை.')
            _check_window(c,lib,month)
            c.execute('SELECT id,prev FROM receipt_entries WHERE receipt_id=%s ORDER BY id DESC LIMIT 1',(rec[0],))
            e=c.fetchone()
            if not e: raise ValueError('இந்தப் பதிவை Admin மட்டுமே அழிக்க முடியும்.')
            eid,prev=e
            _undo_entry(c,rec[0],eid,prev)
    try: db.run(work)
    except ValueError as e: return _fail(str(e))
    return {'success':True,'message':'கடைசிப் பதிவு ரத்து செய்யப்பட்டது.'}


# ------------------------------------------------------------------
#  வரவின அறிக்கைகள் (Admin) — daily | upi | monthly
#  ஒரே வடிவ JSON: columns [{title,type}], rows [[...]], totals [...]; திரை / PDF / Excel மூன்றும் இதையே பயன்படுத்தும்.
#  type: no | text | date | multi (பல வரி) | money | total | int
# ------------------------------------------------------------------
REPORT_HEADS = [
    ('காப்புத்தொகை', 'security_amount'), ('சந்தாத் தொகை', 'annual_amount'),
    ('காலதாமதக் கட்டணம்', 'late_fee'), ('நூல் விலைப் பிடித்தம்', 'book_fine'),
    ('பழைய பத்திரிக்கை விற்பனை', 'newspaper_amount'), ('பழைய நூல்கள் விற்பனை', 'old_book_sale'),
    ('புரவலர்', 'patron'), ('பெரும்புரவலர்', 'chief_patron'), ('கொடையாளர்', 'donor'),
    ('இதர வரவுகள்', 'other_income'),
]
REPORT_TITLES = {
    'daily': 'மாத வரவுகள் — வங்கி அறிக்கைப்படி',
    'upi': 'மாத வரவுகள் — வங்கி அறிக்கைப்படி (As per UPI)',
    'monthly': 'மாதாந்திர வரவின அறிக்கை (மொத்தம் — புள்ளி விவரத்துடன்)',
}
REPORT_FILES = {'daily': 'Receipts_Daily', 'upi': 'Receipts_UPI', 'monthly': 'Receipts_Monthly'}


def _fdate(d):
    """date / 'YYYY-MM-DD' -> 'DD/MM/YYYY'"""
    if not d: return ''
    s = str(d)[:10]
    return '/'.join(reversed(s.split('-'))) if re.fullmatch(r'\d{4}-\d{2}-\d{2}', s) else s


def _num(v):
    n = Decimal(str(v or 0))
    return int(n) if n == n.to_integral_value() else float(n)


def _report_rows(month, include_pending):
    """தேர்ந்த மாதத்தின் வரவுப் பதிவுகள் (நூலகப் பட்டியல் வரிசையில்) + அவற்றின் UPI பரிவர்த்தனைகள்."""
    where = "r.month_year=%s" + ("" if include_pending else " AND r.status='approved'")
    rows = db.fetch_all(
        "SELECT r.id, r.library_name, r.mode, r.status, r.total_amount, r.payment_date, r.payment_dates, r.upi_numbers, "
        "r.visitors, r.issues, r.book_usage, "
        + ", ".join('r.' + c for _, c in REPORT_HEADS) + ", "
        "COALESCE(json_agg(json_build_object('upi',t.upi_number,'date',to_char(t.transaction_date,'YYYY-MM-DD')) "
        "ORDER BY t.transaction_date,t.id) FILTER (WHERE t.id IS NOT NULL),'[]') txs "
        "FROM library_receipts r JOIN libraries l ON l.name=r.library_name AND NOT l.is_test AND (l.inactive_from IS NULL OR l.inactive_from > to_date('01/' || r.month_year, 'DD/MM/YYYY')) "
        "LEFT JOIN receipt_bank_transactions t ON t.receipt_id=r.id "
        "WHERE " + where + " GROUP BY r.id, l.id ORDER BY l.id", (month,))
    return [dict(r) for r in rows]


def _utr_pairs(r):
    """[(utr, 'YYYY-MM-DD'|'')] — வங்கிப் பதிவிலிருந்து; Excel மூலம் ஏற்றியவற்றுக்கு upi_numbers / payment_dates-இலிருந்து."""
    pairs = [(t['upi'], t['date']) for t in (r.get('txs') or [])]
    seen = {u for u, _ in pairs}
    extra = [u for u in re.split(r'[,;\s]+', str(r.get('upi_numbers') or '')) if u and u not in seen]
    dates = [d for d in re.split(r',\s*', str(r.get('payment_dates') or '')) if d]
    for i, u in enumerate(extra):
        d = dates[i] if i < len(dates) else (str(r['payment_date'])[:10] if r.get('payment_date') else '')
        pairs.append((u, d))
    return pairs


LIB_GROUPS = [('மாவட்ட மைய நூலகம்', 'மாவட்ட மைய நூலகம்'), ('முழு நேர', 'முழு நேர நூலகங்கள்'),
              ('கிளை', 'கிளை நூலகங்கள்'), ('ஊர்ப்புற', 'ஊர்ப்புற நூலகங்கள்'), ('பகுதி நேர', 'பகுதி நேர நூலகங்கள்')]


def _group_of(lib_type):
    t = str(lib_type or '')
    for key, title in LIB_GROUPS:       # வரிசை முக்கியம்: 'முழு நேர கிளை' முதலில் முழு நேரத்தில் சேரும்
        if key in t: return title
    return 'பிற நூலகங்கள்'


def build_receipt_report(kind, month, include_pending=False):
    if kind not in REPORT_TITLES: raise ValueError('தெரியாத அறிக்கை')
    month = _valid_month(month)
    all_rows = _report_rows(month, include_pending)
    # மொத்தம் 0 எனில் UPI எண் எதுவாக இருந்தாலும் காட்டக்கூடாது (பழைய placeholder பதிவுகளுக்கும்)
    for r in all_rows:
        if not Decimal(str(r['total_amount'] or 0)):
            r['txs'] = []; r['upi_numbers'] = ''; r['payment_dates'] = ''; r['payment_date'] = None
    income = [r for r in all_rows if r['mode'] == 'income' and Decimal(str(r['total_amount'] or 0)) > 0]
    pending_skipped = 0
    if not include_pending:
        pending_skipped = db.fetch_one("SELECT count(*) c FROM library_receipts WHERE month_year=%s AND status='pending' AND library_name NOT IN (SELECT name FROM libraries WHERE is_test)", (month,))['c']

    def amounts(r): return [Decimal(str(r[c] or 0)) for _, c in REPORT_HEADS] + [Decimal(str(r['total_amount'] or 0))]

    def sums(rs):
        tot = [Decimal(0)] * (len(REPORT_HEADS) + 1)
        for r in rs: tot = [a + b for a, b in zip(tot, amounts(r))]
        return tot

    # தொகை இல்லாத (கூட்டு 0) இன நெடுவரிசைகளை நீக்கு; 'மொத்தம்' எப்போதும் இருக்கும்
    base = sums(income if kind != 'monthly' else all_rows)
    keep = [i for i in range(len(REPORT_HEADS)) if base[i] != 0] + [len(REPORT_HEADS)]
    money_cols = [{'title': REPORT_HEADS[i][0] if i < len(REPORT_HEADS) else 'மொத்தம்',
                   'type': 'money' if i < len(REPORT_HEADS) else 'total'} for i in keep]

    def pick(vals): return [_num(vals[i]) for i in keep]

    notes = []
    if pending_skipped: notes.append(f'ஒப்புதல் நிலுவையில் உள்ள {pending_skipped} பதிவுகள் சேர்க்கப்படவில்லை (ஒப்புதல் அளித்தபின் சேரும்).')

    if kind == 'daily':
        groups = {}
        for r in income:
            if r['payment_date']: groups.setdefault(str(r['payment_date'])[:10], []).append(r)
        cols = [{'title': 'வ.எண்.', 'type': 'no'}, {'title': 'நாள்', 'type': 'date'}] + money_cols
        out = [[i, _fdate(k)] + pick(sums(groups[k])) for i, k in enumerate(sorted(groups), 1)]
        totals = ['', 'மொத்தம்'] + pick(sums([r for g in groups.values() for r in g]))
        notes.append('ஒரே நாளில் பல நூலகங்கள் பதிவு செய்திருந்தால் அவை கூட்டி ஒரே வரியாகக் காட்டப்படும்.')
    elif kind == 'upi':
        recs = sorted((r for r in income if _utr_pairs(r)), key=lambda r: str(r['payment_date'] or '9999'))
        cols = ([{'title': 'வ.எண்.', 'type': 'no'}, {'title': 'நாள்', 'type': 'multi'},
                 {'title': 'Google Pay / PhonePe Transaction UTR எண்', 'type': 'multi'},
                 {'title': 'நூலகத்தின் பெயர்', 'type': 'text'}] + money_cols)
        out = []
        for i, r in enumerate(recs, 1):
            pairs = _utr_pairs(r)
            out.append([i, '\n'.join(_fdate(d) for _, d in pairs), '\n'.join(u for u, _ in pairs), r['library_name']] + pick(amounts(r)))
        totals = ['', '', '', 'மொத்தம்'] + pick(sums(recs))
    else:  # monthly — வகை வாரியாகத் தலைப்புடன்; புள்ளி விவரப் பதிவுகளும் சேரும்
        cols = ([{'title': 'வ.எண்.', 'type': 'no'}, {'title': 'நூலகத்தின் பெயர்', 'type': 'text'},
                 {'title': 'Google Pay / PhonePe Transaction UTR எண்', 'type': 'multi'},
                 {'title': 'தொகை செலுத்திய நாள்', 'type': 'date'}] + money_cols +
                [{'title': 'நடப்பு மாத வாசகர் வருகை', 'type': 'int'}, {'title': 'நடப்பு மாத நூலிரவல்', 'type': 'int'},
                 {'title': 'நடப்பு மாத நூல்கள் பயன்பாடு', 'type': 'int'}])
        types = {r['name']: r['lib_type'] for r in db.fetch_all('SELECT name, lib_type FROM libraries')}
        order = [t for _, t in LIB_GROUPS] + ['பிற நூலகங்கள்']
        buckets = {t: [] for t in order}
        for r in all_rows: buckets[_group_of(types.get(r['library_name']))].append(r)   # வரிசை: நூலகப் பட்டியல் வரிசை
        out = []; n = 0
        def stats(rs):
            return [sum(r['visitors'] or 0 for r in rs), sum(r['issues'] or 0 for r in rs), sum(r['book_usage'] or 0 for r in rs)]
        for t in order:
            if not buckets[t]: continue
            out.append({'section': t})
            for r in buckets[t]:
                n += 1
                out.append([n, r['library_name'], '\n'.join(u for u, _ in _utr_pairs(r)), _fdate(r['payment_date'])]
                           + pick(amounts(r)) + [r['visitors'] or 0, r['issues'] or 0, r['book_usage'] or 0])
            # ஒவ்வொரு வகை முடிவிலும் அந்த வகையின் மொத்தம்
            out.append({'subtotal': ['', t + ' — மொத்தம்', '', ''] + pick(sums(buckets[t])) + stats(buckets[t])})
        # அறிக்கையின் இறுதியில் வகை வாரியான சுருக்கம் (Abstract)
        out.append({'section': 'வகை வாரியான வரவின சுருக்கம் (Abstract)'})
        for t in order:
            if not buckets[t]: continue
            out.append(['', t, '', ''] + pick(sums(buckets[t])) + stats(buckets[t]))
        totals = ['', 'பெரு மொத்தம்', '', ''] + pick(sums(all_rows)) + stats(all_rows)
        total_libs = db.fetch_one("SELECT count(*) c FROM libraries WHERE NOT is_test AND (inactive_from IS NULL OR inactive_from > to_date('01/' || %s, 'DD/MM/YYYY'))", (month,))['c']
        notes.append(f'மொத்த நூலகங்கள் {total_libs} — இம்மாதம் பதிவு செய்தவை {len(all_rows)}.')
    return {'success': True, 'kind': kind, 'month': month, 'title': REPORT_TITLES[kind], 'columns': cols,
            'rows': out, 'totals': totals, 'notes': notes, 'includePending': bool(include_pending)}


# ------------------------------------------------------------------
#  நூலகப் புள்ளி விவர அறிக்கைகள்
#    R4 = உறுப்பினர் · புரவலர் · பெரும்புரவலர் · கொடையாளர்      (kind 'stats')
#    R5 = வாசகர் · நூலிரவல் · நூல்கள் பயன்பாடு                  (kind 'usage')
#  இரண்டிலும் இரு வகை: மாதாந்திரம் (mode=month) | நிதியாண்டு (mode=fy)
#    நிதியாண்டு: scope=full (ஏப்ரல்–மார்ச் முழுவதும்) | scope=upto (ஏப்ரல் முதல் தேர்ந்த மாதம் வரை)
#  R4 அடிப்படை = மார்ச் 2024 (library_stats_base); ஏப்ரல் 2024 முதல் ஒப்புதல் பெற்ற வரவுகளிலிருந்து தானாகக் கணக்கிடப்படும்:
#    புதிய உறுப்பினர் = காப்புத் தொகை ÷ அந்த நூலகத்தின் காப்புத் தொகை கட்டணம்;
#    புரவலர் = தொகை ÷ 1000; பெரும்புரவலர் = தொகை ÷ 5000; கொடையாளர் = தொகை ÷ 10000.
#  R4 நிதியாண்டு அறிக்கை: முந்தைய நிதி ஆண்டு = முந்தைய ஆண்டு இறுதி (மார்ச்) வரையிலான மொத்தம்;
#                         நடப்பு நிதி ஆண்டு = நடப்பு ஆண்டு இறுதி (அல்லது தேர்ந்த மாதம்) வரையிலான மொத்தம்.
# ------------------------------------------------------------------
STATS_PATRON_RATES = (Decimal(1000), Decimal(5000), Decimal(10000))
STATS_FIRST_KEY = '202404'
TA_MONTHS = ['ஜனவரி','பிப்ரவரி','மார்ச்','ஏப்ரல்','மே','ஜூன்','ஜூலை','ஆகஸ்ட்','செப்டம்பர்','அக்டோபர்','நவம்பர்','டிசம்பர்']


def _ta_month(my): return TA_MONTHS[int(my[:2]) - 1] + ' ' + my[3:]


def _fy_label(sy): return f'{sy}-{str(sy + 1)[2:]}'


def _stats_period(mode, month, fy, scope, what):
    """அறிக்கைக் காலத்தைத் தீர்மானி. what = 'புள்ளி விவர' / 'வாசகர் · நூலிரவல் · பயன்பாடு' (தலைப்புக்கு)."""
    if mode not in ('month', 'fy'): raise ValueError('அறிக்கை வகையைத் தேர்ந்தெடுக்கவும்.')
    p = {'mode': mode, 'scope': None, 'upto_label': ''}
    if mode == 'fy' and scope not in ('full', 'upto'): scope = 'full'
    if mode == 'fy' and scope == 'full':
        m = re.fullmatch(r'(\d{4})-(\d{2})', str(fy or '').strip())
        if not m or int(m.group(2)) != (int(m.group(1)) + 1) % 100: raise ValueError('நிதியாண்டைத் தேர்ந்தெடுக்கவும் (உதா: 2025-26).')
        sy = int(m.group(1))
        start_key, end_key = f'{sy}04', f'{sy + 1}03'
        p.update(scope='full', subtitle=f'நிதியாண்டு {_fy_label(sy)} (ஏப்ரல் {sy} – மார்ச் {sy + 1})',
                 fname_part=f'FY_{_fy_label(sy)}', title_part='நிதியாண்டு', cur_sub=_fy_label(sy), month_ref=_fy_label(sy))
    else:
        month = _valid_month(month)
        sy = int(month[3:]) if int(month[:2]) >= 4 else int(month[3:]) - 1
        end_key = _month_key(month)
        if mode == 'month':
            start_key = end_key
            p.update(subtitle='மாதம்: ' + _ta_month(month), fname_part=month.replace('/', '-'), title_part='மாதாந்திரம்', cur_sub='', month_ref=month)
        else:
            start_key = f'{sy}04'
            p.update(scope='upto', subtitle=f'ஏப்ரல் {sy} முதல் {_ta_month(month)} வரை (நிதியாண்டு {_fy_label(sy)})',
                     fname_part='upto_' + month.replace('/', '-'), title_part='நிதியாண்டு (குறிப்பிட்ட மாதம் வரை)',
                     cur_sub=f'{_fy_label(sy)} · {_ta_month(month)} வரை', month_ref=month)
    if end_key < STATS_FIRST_KEY: raise ValueError('ஏப்ரல் 2024 மற்றும் அதற்குப் பிந்தைய மாதங்களுக்கு மட்டுமே கணக்கிட முடியும்.')
    if start_key < STATS_FIRST_KEY: start_key = STATS_FIRST_KEY
    p.update(sy=sy, start_key=start_key, end_key=end_key, prev_key=f'{sy}03', start_my=start_key[4:] + '/' + start_key[:4])
    return p


def _libs_active(start_my):
    return db.fetch_all("SELECT id, name, lib_type FROM libraries WHERE NOT is_test AND (inactive_from IS NULL OR inactive_from > to_date('01/' || %s, 'DD/MM/YYYY')) ORDER BY id", (start_my,))


def _pending_count(start_key, end_key):
    return db.fetch_one("SELECT count(*) c FROM library_receipts WHERE (substr(month_year,4,4) || substr(month_year,1,2)) BETWEEN %s AND %s AND status='pending' AND library_name NOT IN (SELECT name FROM libraries WHERE is_test)", (start_key, end_key))['c']


def build_stats_report(mode, month, fy, include_pending=False, scope=None):
    """R4 — உறுப்பினர் · புரவலர் · பெரும்புரவலர் · கொடையாளர்."""
    P = _stats_period(mode, month, fy, scope, 'புள்ளி விவர')
    start_key, end_key, prev_key, sy = P['start_key'], P['end_key'], P['prev_key'], P['sy']
    title = 'நூலகப் புள்ளி விவர அறிக்கை — ' + P['title_part']
    CATS = ('உறுப்பினர்', 'புரவலர்', 'பெரும்புரவலர்', 'கொடையாளர்')

    base = {r['library_name']: r for r in db.fetch_all('SELECT * FROM library_stats_base')}
    libs = _libs_active(P['start_my'])
    status_sql = '' if include_pending else " AND status='approved'"
    recs = db.fetch_all("SELECT library_name, month_year, security_amount, patron, chief_patron, donor, stat_members, stat_patrons, stat_chief_patrons, stat_donors FROM library_receipts "
                        "WHERE (substr(month_year,4,4) || substr(month_year,1,2)) BETWEEN %s AND %s" + status_sql, (STATS_FIRST_KEY, end_key))
    pending_skipped = 0 if include_pending else _pending_count(start_key, end_key)

    per = {}
    no_fee, fractional = [], []
    for l in libs:
        b = base.get(l['name'])
        per[l['name']] = {'fee': Decimal(str(b['fee'])) if b else Decimal(0),
                          'base': [Decimal(b['members']), Decimal(b['patrons']), Decimal(b['chief_patrons']), Decimal(b['donors'])] if b else [Decimal(0)] * 4,
                          'add': [Decimal(0)] * 4,      # அறிக்கைக் காலத்தில் மட்டும் சேர்ந்தவை (மாதாந்திர)
                          'prev': [Decimal(0)] * 4,     # முந்தைய ஆண்டு இறுதி (மார்ச்) வரை சேர்ந்தவை
                          'cum': [Decimal(0)] * 4,      # அறிக்கைக் காலம் முடிய சேர்ந்தவை
                          'has_base': bool(b)}
    for r in recs:
        p = per.get(r['library_name'])
        if p is None: continue
        sec = Decimal(str(r['security_amount'] or 0))
        if sec > 0 and p['fee'] <= 0:
            if r['library_name'] not in no_fee: no_fee.append(r['library_name'])
        vals = [sec / p['fee'] if p['fee'] > 0 else Decimal(0)] + [Decimal(str(r[c] or 0)) / rate for c, rate in zip(('patron', 'chief_patron', 'donor'), STATS_PATRON_RATES)]
        # Admin மடங்கல்லாத தொகைக்கு நிர்ணயித்த எண்ணிக்கை இருந்தால் அதையே எடுக்கும்
        for i, col in enumerate(('stat_members', 'stat_patrons', 'stat_chief_patrons', 'stat_donors')):
            if r[col] is not None: vals[i] = Decimal(str(r[col]))
        vals = [v.quantize(Decimal('0.01')) for v in vals]
        k = _month_key(r['month_year'])
        for i in range(4):
            p['cum'][i] += vals[i]
            if k <= prev_key: p['prev'][i] += vals[i]
            if k >= start_key: p['add'][i] += vals[i]
        if any(v != v.to_integral_value() for v in vals) and r['library_name'] not in fractional: fractional.append(r['library_name'])
    for p in per.values():
        p['prev_total'] = [a + b for a, b in zip(p['base'], p['prev'])]
        p['cur_total'] = [a + b for a, b in zip(p['base'], p['cum'])]

    dropped = []
    if mode == 'month':
        # மாதாந்திரம்: சேர்க்கை மட்டும். புரவலர் / பெரும்புரவலர் / கொடையாளர் — அறிக்கை முழுவதும் மொத்தம் 0 எனில் அந்த நெடுவரிசை தவிர்க்கப்படும் (உறுப்பினர் எப்போதும் இருக்கும்)
        grand = [sum((per[l['name']]['add'][i] for l in libs), Decimal(0)) for i in range(4)]
        keep = [i for i in range(4) if i == 0 or grand[i] != 0]
        dropped = [CATS[i] for i in range(4) if i not in keep]
        cols = [{'title': 'வ.எண்.', 'type': 'no'}, {'title': 'நூலகத்தின் பெயர்', 'type': 'text'}] + \
               [{'title': CATS[i], 'type': 'int', 'group': 'சேர்க்கை'} for i in keep]
        def row_vals(p): return [_num(p['add'][i]) for i in keep]
        def sum_of(names): return [_num(sum((per[n]['add'][i] for n in names), Decimal(0))) for i in range(4) if i in keep]
    else:
        # நிதியாண்டு: ஒவ்வொரு வகைக்கும் (முந்தைய நிதி ஆண்டு | நடப்பு நிதி ஆண்டு | மொத்தம்)
        #   முந்தைய = முந்தைய ஆண்டு இறுதி வரையிலான மொத்தம்; நடப்பு = நடப்பு நிதி ஆண்டில் (அல்லது தேர்ந்த மாதம் வரை) சேர்ந்தவை மட்டும்; மொத்தம் = முந்தைய + நடப்பு
        prev_sub = _fy_label(sy - 1)
        cols = [{'title': 'வ.எண்.', 'type': 'no'}, {'title': 'நூலகத்தின் பெயர்', 'type': 'text'}]
        for n in CATS:
            cols.append({'title': 'முந்தைய நிதி ஆண்டு', 'sub': prev_sub, 'type': 'int', 'group': n})
            cols.append({'title': 'நடப்பு நிதி ஆண்டு', 'sub': P['cur_sub'], 'type': 'int', 'group': n})
            cols.append({'title': 'மொத்தம்', 'type': 'int', 'group': n})
        def row_vals(p):
            o = []
            for i in range(4): o += [_num(p['prev_total'][i]), _num(p['add'][i]), _num(p['cur_total'][i])]
            return o
        def sum_of(names):
            o = []
            for i in range(4):
                o += [_num(sum((per[n][k][i] for n in names), Decimal(0))) for k in ('prev_total', 'add', 'cur_total')]
            return o

    order = [t for _, t in LIB_GROUPS] + ['பிற நூலகங்கள்']
    buckets = {t: [] for t in order}
    for l in libs: buckets[_group_of(l['lib_type'])].append(l['name'])
    out, n = [], 0
    for t in order:
        if not buckets[t]: continue
        out.append({'section': t})
        for name in buckets[t]:
            n += 1
            out.append([n, name] + row_vals(per[name]))
        out.append({'subtotal': ['', f'{t} — மொத்தம் ({len(buckets[t])})'] + sum_of(buckets[t])})
    out.append({'section': 'வகை வாரியான நூலகங்களின் சுருக்கம் (Abstract)'})
    for t in order:
        if buckets[t]: out.append(['', f'{t} ({len(buckets[t])})'] + sum_of(buckets[t]))
    totals = ['', f'பெரு மொத்தம் ({len(libs)} நூலகங்கள்)'] + sum_of([l['name'] for l in libs])

    if mode == 'month':
        notes = ['சேர்க்கை = இந்த மாதத்தில் மட்டும் சேர்ந்த உறுப்பினர் / புரவலர் / பெரும்புரவலர் / கொடையாளர் எண்ணிக்கை.']
        if dropped: notes.append('இம்மாதம் சேர்க்கை இல்லாததால் தவிர்க்கப்பட்ட நெடுவரிசைகள்: ' + ', '.join(dropped) + '.')
    else:
        notes = ['முந்தைய நிதி ஆண்டு = முந்தைய ஆண்டு இறுதி (மார்ச் ' + str(sy) + ') வரையிலான மொத்த எண்ணிக்கை (மார்ச் 2024 அடிப்படை + அதன்பின் சேர்ந்தவை); '
                 'நடப்பு நிதி ஆண்டு = ' + ('இந்த நிதி ஆண்டில்' if P['scope'] == 'full' else 'ஏப்ரல் ' + str(sy) + ' முதல் ' + _ta_month(month) + ' வரை') + ' சேர்ந்தவை மட்டும்; '
                 'மொத்தம் = முந்தைய நிதி ஆண்டு + நடப்பு நிதி ஆண்டு.']
    notes.append('கணக்கீடு: உறுப்பினர் = காப்புத் தொகை ÷ நூலகத்தின் கட்டணம்; புரவலர் = தொகை ÷ 1000; பெரும்புரவலர் = தொகை ÷ 5000; கொடையாளர் = தொகை ÷ 10000.')
    if pending_skipped: notes.append(f'ஒப்புதல் நிலுவையில் உள்ள {pending_skipped} பதிவுகள் சேர்க்கப்படவில்லை.')
    nb = [l['name'] for l in libs if not per[l['name']]['has_base']]
    if nb: notes.append(f'மார்ச் 2024 அடிப்படைத் தரவு ஏற்றப்படாத நூலகங்கள் {len(nb)} — அவற்றுக்கு அடிப்படை எண்ணிக்கை 0 எனக் கொள்ளப்பட்டது (தரவு ஏற்றம் › 2E).')
    if no_fee: notes.append('காப்புத் தொகை கட்டணம் இல்லாததால் உறுப்பினர் எண்ணிக்கை கணக்கிட முடியாத நூலகங்கள் (' + str(len(no_fee)) + '): ' + ', '.join(no_fee[:10]) + (' …' if len(no_fee) > 10 else ''))
    if fractional: notes.append('வகுத்தபின் முழு எண்ணாக வராத தொகை உள்ள நூலகங்கள் (' + str(len(fractional)) + '): ' + ', '.join(fractional[:10]) + (' …' if len(fractional) > 10 else '') + ' — தசமத்துடன் காட்டப்படுகிறது.')
    return {'success': True, 'kind': 'stats', 'mode': mode, 'month': P['month_ref'], 'title': title, 'subtitle': P['subtitle'],
            'file': 'Library_Stats_' + P['fname_part'], 'columns': cols, 'rows': out, 'totals': totals, 'notes': notes, 'includePending': bool(include_pending)}


def build_usage_report(mode, month, fy, include_pending=False, scope=None):
    """R5 — வாசகர் வருகை · நூலிரவல் · நூல்கள் பயன்பாடு (நூலகம் வாரியாக, வகை வாரியாக, இறுதியில் Abstract)."""
    P = _stats_period(mode, month, fy, scope, 'வாசகர் · நூலிரவல் · பயன்பாடு')
    start_key, end_key = P['start_key'], P['end_key']
    title = 'வாசகர் / நூலிரவல் / பயன்பாடு அறிக்கை — ' + P['title_part']
    libs = _libs_active(P['start_my'])
    status_sql = '' if include_pending else " AND status='approved'"
    recs = db.fetch_all("SELECT library_name, COALESCE(sum(visitors),0) v, COALESCE(sum(issues),0) i, COALESCE(sum(book_usage),0) u, count(*) n FROM library_receipts "
                        "WHERE (substr(month_year,4,4) || substr(month_year,1,2)) BETWEEN %s AND %s" + status_sql + " GROUP BY library_name", (start_key, end_key))
    got = {r['library_name']: [int(r['v']), int(r['i']), int(r['u'])] for r in recs}
    pending_skipped = 0 if include_pending else _pending_count(start_key, end_key)

    cols = [{'title': 'வ.எண்.', 'type': 'no'}, {'title': 'நூலகத்தின் பெயர்', 'type': 'text'},
            {'title': 'வாசகர் வருகை', 'type': 'int'}, {'title': 'நூலிரவல்', 'type': 'int'}, {'title': 'நூல்கள் பயன்பாடு', 'type': 'int'}]
    def row_vals(name): return got.get(name, [0, 0, 0])
    def sum_of(names):
        return [sum(got.get(n, [0, 0, 0])[i] for n in names) for i in range(3)]
    order = [t for _, t in LIB_GROUPS] + ['பிற நூலகங்கள்']
    buckets = {t: [] for t in order}
    for l in libs: buckets[_group_of(l['lib_type'])].append(l['name'])
    out, n = [], 0
    for t in order:
        if not buckets[t]: continue
        out.append({'section': t})
        for name in buckets[t]:
            n += 1
            out.append([n, name] + row_vals(name))
        out.append({'subtotal': ['', f'{t} — மொத்தம் ({len(buckets[t])})'] + sum_of(buckets[t])})
    out.append({'section': 'வகை வாரியான நூலகங்களின் சுருக்கம் (Abstract)'})
    for t in order:
        if buckets[t]: out.append(['', f'{t} ({len(buckets[t])})'] + sum_of(buckets[t]))
    names = [l['name'] for l in libs]
    totals = ['', f'பெரு மொத்தம் ({len(libs)} நூலகங்கள்)'] + sum_of(names)
    reported = sum(1 for nm in names if nm in got)
    notes = [('இந்த மாதம்' if mode == 'month' else 'அறிக்கைக் காலத்தில்') + f' புள்ளி விவரம் பதிவு செய்த நூலகங்கள் {reported} / {len(libs)}.']
    if mode == 'fy': notes.append('நிதியாண்டு அறிக்கையில் ஒவ்வொரு நூலகத்துக்கும் ஏப்ரல் முதல் அறிக்கைக் காலம் முடிய உள்ள மாதங்களின் கூட்டுத்தொகை காட்டப்படுகிறது.')
    if pending_skipped: notes.append(f'ஒப்புதல் நிலுவையில் உள்ள {pending_skipped} பதிவுகள் சேர்க்கப்படவில்லை.')
    return {'success': True, 'kind': 'usage', 'mode': mode, 'month': P['month_ref'], 'title': title, 'subtitle': P['subtitle'],
            'file': 'Library_Usage_' + P['fname_part'], 'columns': cols, 'rows': out, 'totals': totals, 'notes': notes, 'includePending': bool(include_pending)}


def _build_any(kind):
    month, pend = _report_args()
    a = request.args
    if kind == 'stats':
        return build_stats_report(a.get('mode') or 'month', month, a.get('fy'), pend, a.get('scope'))
    if kind == 'usage':
        return build_usage_report(a.get('mode') or 'month', month, a.get('fy'), pend, a.get('scope'))
    return build_receipt_report(kind, month, pend)


def _report_args():
    return (request.args.get('month') or '').strip(), request.args.get('pending') in ('1', 'true', 'on')


@receipts.get('/receipts/admin/report/<kind>.json')
def receipt_report_json(kind):
    if not _admin(): return jsonify(success=False, message='Admin அனுமதி தேவை'), 403
    try: return jsonify(_build_any(kind))
    except ValueError as e: return jsonify(success=False, message=str(e)), 400
    except Exception:
        current_app.logger.exception('Receipt report')
        return jsonify(success=False, message='அறிக்கையை உருவாக்க முடியவில்லை.'), 500


@receipts.get('/receipts/admin/report/<kind>.xlsx')
def receipt_report_xlsx(kind):
    if not _admin(): return jsonify(success=False, message='Admin அனுமதி தேவை'), 403
    try: d = _build_any(kind)
    except ValueError as e: return jsonify(success=False, message=str(e)), 400
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter
    from urllib.parse import quote
    from flask import Response
    wb = Workbook(); ws = wb.active; ws.title = 'வரவின அறிக்கை'[:31]
    thin = Side(style='thin', color='000000'); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    fill = PatternFill('solid', fgColor='E8EFF9'); bold = Font(bold=True)
    cols = d['columns']; n = len(cols)
    for r_i, (txt, size) in enumerate([('திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு', 14), (d['title'], 12), (d.get('subtitle') or ('மாதம்: ' + d['month']), 12)], 1):
        c = ws.cell(row=r_i, column=1, value=txt); c.font = Font(bold=True, size=size); c.alignment = Alignment(horizontal='center')
        ws.merge_cells(start_row=r_i, start_column=1, end_row=r_i, end_column=n)
    hr = 5
    grouped = any(c.get('group') for c in cols)
    def hdr(cell, text):
        cell.value = text; cell.font = bold; cell.fill = fill; cell.border = box
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    if not grouped:
        for c_i, col in enumerate(cols, 1): hdr(ws.cell(row=hr, column=c_i), col['title'])
        ws.row_dimensions[hr].height = 48
        first = hr + 1
    else:
        # இரு வரித் தலைப்பு: குழுத் தலைப்பு (வரி 1) → துணைத் தலைப்பு (வரி 2); குழு இல்லாத நெடுவரிசைகள் இரு வரிகளையும் இணைக்கும்
        i = 0
        while i < n:
            col = cols[i]
            if col.get('group'):
                j = i
                while j + 1 < n and cols[j + 1].get('group') == col['group']: j += 1
                hdr(ws.cell(row=hr, column=i + 1), col['group'])
                for k in range(i + 1, j + 2): ws.cell(row=hr, column=k).border = box; ws.cell(row=hr, column=k).fill = fill
                if j > i: ws.merge_cells(start_row=hr, start_column=i + 1, end_row=hr, end_column=j + 1)
                for k in range(i, j + 1):
                    hdr(ws.cell(row=hr + 1, column=k + 1), cols[k]['title'] + ('\n' + cols[k]['sub'] if cols[k].get('sub') else ''))
                i = j + 1
            else:
                hdr(ws.cell(row=hr, column=i + 1), col['title'])
                ws.cell(row=hr + 1, column=i + 1).border = box; ws.cell(row=hr + 1, column=i + 1).fill = fill
                ws.merge_cells(start_row=hr, start_column=i + 1, end_row=hr + 1, end_column=i + 1)
                i += 1
        ws.row_dimensions[hr].height = 24; ws.row_dimensions[hr + 1].height = 40
        first = hr + 2
    def put(row, vals, is_total=False):
        for c_i, (col, v) in enumerate(zip(cols, vals), 1):
            x = ws.cell(row=row, column=c_i, value=v); x.border = box
            if col['type'] in ('money', 'total'): x.number_format = '#,##0.00'
            if col['type'] == 'multi': x.alignment = Alignment(wrap_text=True, vertical='top')
            if col['type'] in ('no', 'date'): x.alignment = Alignment(horizontal='center', vertical='top')
            if is_total: x.font = bold; x.fill = fill
    r = first
    for vals in d['rows']:
        if isinstance(vals, dict) and 'subtotal' in vals: put(r, vals['subtotal'], True)
        elif isinstance(vals, dict):
            x = ws.cell(row=r, column=1, value=vals['section']); x.font = bold; x.fill = fill
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=n)
            for c_i in range(1, n + 1): ws.cell(row=r, column=c_i).border = box
        else: put(r, vals)
        r += 1
    put(r, d['totals'], True)
    for c_i, col in enumerate(cols, 1):
        w = {'no': 6, 'date': 13, 'multi': 20, 'text': 30, 'money': 11, 'total': 13, 'int': 14, 'rate': 13}[col['type']]
        ws.column_dimensions[get_column_letter(c_i)].width = w
    ws.freeze_panes = ws.cell(row=first, column=1)
    ws.page_setup.orientation = 'portrait' if d.get('kind') in ('stats', 'usage') else 'landscape'; ws.page_setup.paperSize = 9; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f'{hr}:{first - 1}'
    buf = io.BytesIO(); wb.save(buf)
    fname = (d['file'] + '.xlsx') if d.get('file') else '%s_%s.xlsx' % (REPORT_FILES[kind], d['month'].replace('/', '-'))
    return Response(buf.getvalue(), mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': 'attachment; filename="report.xlsx"; filename*=UTF-8\'\'' + quote(fname)})

# ------------------------------------------------------------------
#  நூலகர் திரை — "நூலக வரவுத் தொகைக்கு ஒப்புதல்" (ஒப்புகை ரசீது PDF)
#  அனுமதிக்கப்பட்ட சில்லறைச் செலவினம் போலவே: ஒப்புதல் பெற்ற மாதங்கள் பட்டியல் → மாதம் தேர்வு → அந்த மாதத்துக்கு மட்டும் PDF
#  (PDF-ஐ உலாவி உருவாக்கும்; இங்கே தரவு மட்டும் தரப்படும்)
# ------------------------------------------------------------------
RECEIPT_BANK_ACCOUNT = os.environ.get('RECEIPT_BANK_ACCOUNT', '2981000402022914')   # திண்டுக்கல் மாவட்ட நூலக அலுவலர் வங்கி கணக்கு எண்
RECEIPT_ACK_ITEMS = [('காப்புத் தொகை', 'security_amount'), ('ஆண்டுச் சந்தா', 'annual_amount'),
                     ('காலதாமதக் கட்டணம்', 'late_fee'), ('நூல் விலைப் பிடித்தம்', 'book_fine'),
                     ('பழைய நாளிதழ்கள் விற்பனை', 'newspaper_amount'), ('பழைய நூல்கள் விற்பனை', 'old_book_sale'),
                     ('புரவலர்', 'patron'), ('பெரும்புரவலர்', 'chief_patron'), ('கொடையாளர்', 'donor'), ('இதர வரவுகள்', 'other_income')]
_W_ONES = ['', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten', 'Eleven', 'Twelve', 'Thirteen',
           'Fourteen', 'Fifteen', 'Sixteen', 'Seventeen', 'Eighteen', 'Nineteen']
_W_TENS = ['', '', 'Twenty', 'Thirty', 'Forty', 'Fifty', 'Sixty', 'Seventy', 'Eighty', 'Ninety']


def _w999(n):
    out = []
    if n >= 100: out.append(_W_ONES[n // 100] + ' Hundred'); n %= 100
    if n >= 20: out.append(_W_TENS[n // 10] + ((' ' + _W_ONES[n % 10]) if n % 10 else ''))
    elif n: out.append(_W_ONES[n])
    return ' '.join(out)


def _rupees_words(amount):
    """576 -> 'Five Hundred Seventy Six Rupees Only' (இந்திய முறை: Crore / Lakh / Thousand)"""
    amt = Decimal(str(amount or 0)).quantize(Decimal('0.01'))
    rupees, paise = int(amt), int((amt - int(amt)) * 100)
    parts = []
    for div, name in ((10000000, 'Crore'), (100000, 'Lakh'), (1000, 'Thousand')):
        q, rupees = divmod(rupees, div)
        if q: parts.append(_w999(q) + ' ' + name)
    if rupees: parts.append(_w999(rupees))
    text = ' '.join(parts) or 'Zero'
    text += ' Rupees'
    if paise: text += ' and ' + _w999(paise) + ' Paise'
    return text + ' Only'


def getApprovedReceiptMonths(libraryName):
    """இந்த நூலகத்தின் ஒப்புதல் பெற்ற வரவு மாதங்கள் (புதியது முதலில்) — பணம் செலுத்தியவை மட்டும்; புள்ளி விவரம் மட்டும் பதிவு செய்த மாதங்கள் வராது."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    rows = db.fetch_all("SELECT month_year FROM library_receipts WHERE library_name=%s AND status='approved' AND mode='income' AND total_amount>0 "
                        "ORDER BY substr(month_year,4,4) DESC, substr(month_year,1,2) DESC", (str(libraryName or '').strip(),))
    months = [r['month_year'] for r in rows if in_active_fy(r['month_year'])]   # 2026-2027 நிதி ஆண்டு மட்டும்
    if not months: return _fail('இந்த நூலகத்துக்கு 2026-2027 நிதி ஆண்டில் ஒப்புதல் பெற்ற வரவுப் பதிவுகள் எதுவும் இல்லை.')
    return {'success': True, 'months': months}


def _ack_date(month_year):
    """ஒப்புகை நாள் = அந்த மாதத்துக்கு அடுத்த மாதத்தின் 1-ஆம் தேதி (எ.கா. 06/2026 -> 01/07/2026).
    அது சனி / ஞாயிறு அல்லது விடுமுறை நாளாக இருந்தால், அடுத்த முதல் வேலை நாள்."""
    m, y = (int(x) for x in str(month_year).strip().split('/'))
    d = dt.date(y + (m == 12), 1 if m == 12 else m + 1, 1)
    hol = {r['holiday_date'] for r in db.fetch_all(
        "SELECT holiday_date FROM holidays WHERE holiday_date BETWEEN %s AND %s", (d, d + dt.timedelta(days=30)))}
    while d.weekday() >= 5 or d in hol:
        d += dt.timedelta(days=1)
    return d


def getReceiptAcknowledgement(libraryName, monthYear):
    """ஒப்புகை ரசீதுக்கான தரவு — தொகை உள்ள இனங்கள் மட்டும்."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    name, my = str(libraryName or '').strip(), str(monthYear or '').strip()
    r = db.fetch_one("SELECT r.*, COALESCE(json_agg(json_build_object('upi',t.upi_number,'date',to_char(t.transaction_date,'YYYY-MM-DD')) "
                     "ORDER BY t.transaction_date,t.id) FILTER (WHERE t.id IS NOT NULL),'[]') txs "
                     "FROM library_receipts r LEFT JOIN receipt_bank_transactions t ON t.receipt_id=r.id "
                     "WHERE r.library_name=%s AND r.month_year=%s GROUP BY r.id", (name, my))
    if not r: return _fail('இந்த மாதத்துக்கு வரவுப் பதிவு இல்லை.')
    if r['status'] != 'approved': return _fail('இந்த மாத வரவு இன்னும் ஒப்புதல் பெறவில்லை.')
    total = Decimal(str(r['total_amount'] or 0))
    if r['mode'] != 'income' or total <= 0: return _fail('இந்த மாதம் பணம் செலுத்திய வரவு இல்லை.')
    pairs = _utr_pairs(dict(r))
    items = [{'desc': title, 'amount': _num(r[col])} for title, col in RECEIPT_ACK_ITEMS if Decimal(str(r[col] or 0)) > 0]
    try: ack = _ack_date(r['month_year']).strftime('%d/%m/%Y')
    except (ValueError, TypeError): ack = ''
    return {'success': True, 'library': r['library_name'], 'month': r['month_year'], 'ackDate': ack or '',
            'total': _num(total), 'inWords': _rupees_words(total), 'account': RECEIPT_BANK_ACCOUNT,
            'utrs': '/'.join(u for u, _ in pairs), 'dates': '/'.join(_fdate(d) for _, d in pairs if d), 'items': items}


def getReceiptWindow():
    """நூலகர் திரைக்கு: வரவினப் பதிவுக் காலம் (Admin அமைத்தது)."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    if session.get('tester'):      # சோதனை உள்நுழைவு: படிவம் எப்போதும் திறக்கும் (பிற நூலகங்களுக்குச் சேமிப்பில் வரம்பு உண்டு)
        return dict(window_info(), success=True, state='open')
    return dict(window_info(), success=True)


# ------------------------------------------------------------------
#  கட்டண மடங்கு விதிகள் — காப்புத் தொகை (நூலகம் வாரியாக), புரவலர் / பெரும்புரவலர் / கொடையாளர் (பொது)
#  நூலகர் உள்ளிடும் தொகை இவற்றின் மடங்காக மட்டுமே இருக்க வேண்டும்; Admin இவற்றைத் திருத்தலாம்.
# ------------------------------------------------------------------
DEFAULT_RATES = {'patron': Decimal(1000), 'chief_patron': Decimal(5000), 'donor': Decimal(10000)}
RATE_LABELS = {'patron': 'புரவலர்', 'chief_patron': 'பெரும்புரவலர்', 'donor': 'கொடையாளர்'}


def _rates():
    """Admin அமைத்த கட்டணங்கள்; அமைக்கப்படாவிட்டால் 1000 / 5000 / 10000."""
    out = dict(DEFAULT_RATES)
    try:
        for r in db.fetch_all('SELECT key, value FROM receipt_fee_rules'):
            v = Decimal(str(r['value']))
            if r['key'] in out and v > 0: out[r['key']] = v
    except Exception:
        current_app.logger.warning('receipt_fee_rules படிக்க முடியவில்லை — இயல்புநிலை பயன்படுகிறது', exc_info=True)
    return out


def _lib_fee(lib):
    r = db.fetch_one('SELECT fee FROM library_stats_base WHERE library_name=%s', (lib,))
    return Decimal(str(r['fee'])) if r and r['fee'] else Decimal(0)


def _sub_rate(lib):
    """ஒரு உறுப்பினரின் ஆண்டுச் சந்தா: மாவட்ட மைய நூலகம் ₹10, பிற நூலகங்கள் ₹5."""
    return 10 if 'மாவட்ட மைய' in lib else 5


def _fmt(d):
    d = Decimal(str(d))
    return str(int(d)) if d == d.to_integral_value() else str(d)


def _multiples_error(lib, security, patron, chief, donor, rates=None, fee=None, subscription=0):
    """தவறு இருந்தால் தமிழ்ச் செய்தி; இல்லையெனில் None."""
    rates = rates or _rates()
    fee = _lib_fee(lib) if fee is None else Decimal(str(fee))
    errs = []
    sec = Decimal(str(security or 0))
    if sec > 0 and fee > 0 and sec % fee != 0:
        errs.append(f'காப்புத் தொகை ₹{_fmt(sec)} தவறு. இந்த நூலகத்தின் உறுப்பினர் காப்புத் தொகை கட்டணம் ₹{_fmt(fee)}; அதன் மடங்காக மட்டுமே உள்ளிட முடியும்; மடங்காக இல்லாத தொகைக்கு Admin-ஐத் தொடர்பு கொள்ளுங்கள்.')
    annual = Decimal(str(subscription or 0)); per = _sub_rate(lib)
    if annual > 0 and annual % per != 0:
        errs.append(f'சந்தாத் தொகை ₹{_fmt(annual)} தவறு. ₹{per}-இன் மடங்காக மட்டுமே உள்ளிட முடியும்; மடங்காக இல்லாத தொகைக்கு Admin-ஐத் தொடர்பு கொள்ளுங்கள்.')
    for key, val in (('patron', patron), ('chief_patron', chief), ('donor', donor)):
        v = Decimal(str(val or 0)); rate = rates[key]
        if v > 0 and v % rate != 0:
            errs.append(f'{RATE_LABELS[key]} தொகை ₹{_fmt(v)} தவறு. ₹{_fmt(rate)}-இன் மடங்காக இல்லை; மடங்காக இல்லாத தொகைக்கு Admin-ஐத் தொடர்பு கொள்ளுங்கள்.')
    return ' '.join(errs) or None



STAT_COLS = {'security_amount': 'stat_members', 'patron': 'stat_patrons', 'chief_patron': 'stat_chief_patrons', 'donor': 'stat_donors'}
STAT_LABELS = {'security_amount': 'உறுப்பினர்', 'patron': 'புரவலர்', 'chief_patron': 'பெரும்புரவலர்', 'donor': 'கொடையாளர்'}


def _violating_keys(lib, security, patron, chief, donor, rates=None, fee=None):
    """மடங்கு விதி மீறும் இனங்கள் (security_amount / patron / chief_patron / donor)."""
    rates = rates or _rates()
    fee = _lib_fee(lib) if fee is None else Decimal(str(fee))
    out = []
    sec = Decimal(str(security or 0))
    if sec > 0 and fee > 0 and sec % fee != 0: out.append('security_amount')
    for k, v in (('patron', patron), ('chief_patron', chief), ('donor', donor)):
        v = Decimal(str(v or 0))
        if v > 0 and v % rates[k] != 0: out.append(k)
    return out


def _stat_counts(raw, violating):
    """Admin உள்ளிட்ட புள்ளி விவர எண்ணிக்கைகள். மீறும் இனங்களுக்குக் கட்டாயம்; மற்றவற்றுக்கு NULL (தானாகக் கணக்கு)."""
    raw = raw or {}; out = {}
    for k in STAT_COLS:
        v = raw.get(k)
        if k in violating:
            if v in (None, ''): raise ValueError(f'{STAT_LABELS[k]}: தொகை மடங்காக இல்லை — இந்த மாதப் புள்ளி விவரத்தில் எடுக்க வேண்டிய எண்ணிக்கையை உள்ளிடவும்.')
            try: n = Decimal(str(v).strip())
            except Exception: raise ValueError(f'{STAT_LABELS[k]}: எண்ணிக்கை சரியாக இல்லை.')
            if not n.is_finite() or n < 0: raise ValueError(f'{STAT_LABELS[k]}: எண்ணிக்கை சரியாக இல்லை.')
            out[k] = n.quantize(Decimal('0.01'))
        else:
            out[k] = None
    return out

def getReceiptRules(lib=None):
    """நூலகர் படிவத்தில் காட்ட: இந்த நூலகத்தின் காப்புத் தொகை கட்டணம் + புரவலர் கட்டணங்கள்."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    rates = _rates()
    return {'success': True, 'fee': float(_lib_fee(str(lib or '').strip())) if lib else 0,
            'rate': _sub_rate(str(lib or '')) if lib else 0,
            'patron': float(rates['patron']), 'chiefPatron': float(rates['chief_patron']), 'donor': float(rates['donor'])}


def _audit(c, action, reason):
    c.execute("INSERT INTO receipt_admin_audit(transaction_id,action,reason,admin_name) VALUES(NULL,%s,%s,%s)",
              (action, reason, session.get('admin_user', 'Admin')))


@receipts.get('/receipts/admin/fee-rules')
def fee_rules_get():
    """நூலக மேலாண்மை > வரவினக் கட்டண விதிகள்: வகை வாரியாக → நூலகம் வாரியாக."""
    if not _admin(): return jsonify(success=False, message='Admin உள்நுழைவு தேவை'), 401
    rates = _rates()
    rows = db.fetch_all("SELECT l.id, l.name, COALESCE(l.lib_type,'') lib_type, COALESCE(b.fee,0) fee FROM libraries l "
                        "LEFT JOIN library_stats_base b ON b.library_name=l.name "
                        "WHERE NOT l.is_office AND (l.inactive_from IS NULL OR l.inactive_from > CURRENT_DATE) ORDER BY l.lib_type, l.id")
    return jsonify(success=True, rates={k: float(v) for k, v in rates.items()},
                   libraries=[{'id': r['id'], 'name': r['name'], 'type': r['lib_type'] or 'வகை குறிப்பிடப்படவில்லை', 'fee': float(r['fee'])} for r in rows])


@receipts.post('/receipts/admin/fee-rules')
def fee_rules_save():
    """பொதுக் கட்டணங்கள் (புரவலர் / பெரும்புரவலர் / கொடையாளர்) மற்றும்/அல்லது நூலகக் காப்புத் தொகை கட்டணங்கள்.
    body: {rates:{patron,chief_patron,donor}, fees:[{name,fee}], type_fee:{type,fee}}"""
    if not _admin(): return jsonify(success=False, message='Admin உள்நுழைவு தேவை'), 401
    j = request.get_json(silent=True) or {}
    try:
        new_rates = {}
        for k, v in (j.get('rates') or {}).items():
            if k not in DEFAULT_RATES: continue
            n = _money(v)
            if n <= 0: raise ValueError(f'{RATE_LABELS[k]} கட்டணம் 0-ஐ விட அதிகமாக இருக்க வேண்டும்.')
            new_rates[k] = n
        fees = {}
        for it in (j.get('fees') or []):
            name = str(it.get('name') or '').strip()
            if name: fees[name] = _money(it.get('fee'))
        tf = j.get('type_fee') or None
        type_fee = (str(tf.get('type') or '').strip(), _money(tf.get('fee'))) if tf else None
    except ValueError as e:
        return jsonify(success=False, message=str(e)), 400

    def work(conn):
        notes = []
        with conn.cursor() as c:
            for k, v in new_rates.items():
                c.execute('SELECT value FROM receipt_fee_rules WHERE key=%s', (k,)); old = c.fetchone()
                oldv = Decimal(str(old[0])) if old else DEFAULT_RATES[k]
                if oldv == v: continue
                c.execute('INSERT INTO receipt_fee_rules(key,value) VALUES(%s,%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()', (k, v))
                notes.append(f'{RATE_LABELS[k]} ₹{_fmt(oldv)}→₹{_fmt(v)}')
            targets = dict(fees)
            if type_fee:
                c.execute("SELECT name FROM libraries WHERE COALESCE(lib_type,'')=%s OR (%s='வகை குறிப்பிடப்படவில்லை' AND COALESCE(lib_type,'')='')", (type_fee[0], type_fee[0]))
                for (n,) in c.fetchall(): targets[n] = type_fee[1]
            changed = 0
            for name, v in targets.items():
                c.execute('SELECT 1 FROM libraries WHERE name=%s', (name,))
                if not c.fetchone(): continue
                c.execute('SELECT fee FROM library_stats_base WHERE library_name=%s', (name,)); old = c.fetchone()
                if old and Decimal(str(old[0])) == v: continue
                c.execute('INSERT INTO library_stats_base(library_name,fee) VALUES(%s,%s) ON CONFLICT(library_name) DO UPDATE SET fee=EXCLUDED.fee, updated_at=now()', (name, v))
                changed += 1
                if len(targets) <= 5: notes.append(f'{name}: காப்புத் தொகை கட்டணம் ₹{_fmt(old[0]) if old else 0}→₹{_fmt(v)}')
            if changed and len(targets) > 5: notes.append(f'{changed} நூலகங்களின் காப்புத் தொகை கட்டணம் மாற்றப்பட்டது' + (f' (வகை: {type_fee[0]} → ₹{_fmt(type_fee[1])})' if type_fee else ''))
            if notes: _audit(c, 'fee_rules', '; '.join(notes))
        return notes
    try: notes = db.run(work)
    except Exception:
        current_app.logger.exception('fee_rules_save')
        return jsonify(success=False, message='சேமிக்க முடியவில்லை.'), 500
    return jsonify(success=True, message='சேமிக்கப்பட்டது.' if notes else 'மாற்றம் எதுவும் இல்லை.')



@receipts.get('/receipts/admin/violations')
def multiples_violations():
    """இதுவரை ஏற்றப்பட்ட / பதிவான எல்லா ஆண்டுப் பதிவுகளிலும் மடங்கு விதி மீறியவை (Admin ஏற்றுக்கொண்டவை தவிர)."""
    if not _admin(): return jsonify(success=False, message='Admin உள்நுழைவு தேவை'), 401
    r = _rates()
    rows = db.fetch_all(
        "SELECT r.*, COALESCE(b.fee,0) fee, COALESCE(json_agg(json_build_object('upi',t.upi_number,'amount',t.amount,'date',t.transaction_date)) "
        "FILTER(WHERE t.id IS NOT NULL),'[]') transactions FROM library_receipts r "
        "LEFT JOIN library_stats_base b ON b.library_name=r.library_name "
        "LEFT JOIN receipt_bank_transactions t ON t.receipt_id=r.id "
        "WHERE r.mode='income' AND NOT r.multiples_ok AND ("
        " (COALESCE(b.fee,0)>0 AND r.security_amount>0 AND r.security_amount %% b.fee <> 0)"
        " OR (r.patron>0 AND r.patron %% %s <> 0) OR (r.chief_patron>0 AND r.chief_patron %% %s <> 0) OR (r.donor>0 AND r.donor %% %s <> 0)) "
        "GROUP BY r.id, b.fee ORDER BY substr(r.month_year,4,4), substr(r.month_year,1,2), r.library_name",
        (r['patron'], r['chief_patron'], r['donor']))
    out = []
    for x in rows:
        x = dict(x); bad = []
        fee = Decimal(str(x['fee']))
        if fee > 0 and Decimal(str(x['security_amount'])) > 0 and Decimal(str(x['security_amount'])) % fee != 0: bad.append('security_amount')
        for k in ('patron', 'chief_patron', 'donor'):
            if Decimal(str(x[k])) > 0 and Decimal(str(x[k])) % r[k] != 0: bad.append(k)
        x['bad'] = bad; x['fee'] = float(fee)
        out.append(x)
    return jsonify(success=True, rows=out, rates={k: float(v) for k, v in r.items()})

EDIT_FIELDS = (('security_amount', 'காப்புத்தொகை'), ('annual_amount', 'சந்தாத் தொகை'), ('late_fee', 'காலதாமதக் கட்டணம்'),
               ('book_fine', 'நூல் விலைப் பிடித்தம்'), ('newspaper_amount', 'பழைய பத்திரிக்கை விற்பனை'),
               ('old_book_sale', 'பழைய நூல்கள் விற்பனை'), ('patron', 'புரவலர்'), ('chief_patron', 'பெரும்புரவலர்'),
               ('donor', 'கொடையாளர்'), ('other_income', 'இதர வரவுகள்'))
EDIT_INTS = (('visitors', 'வாசகர்'), ('issues', 'நூலிரவல்'), ('book_usage', 'நூல்கள் பயன்பாடு'), ('book_stock', 'நூல் இருப்பு'))


@receipts.post('/receipts/admin/approved/<int:rid>/edit')
def approved_edit(rid):
    """ஒப்புதல் பெற்ற பதிவைத் திருத்துதல் (Admin). காரணம் கட்டாயம்; பழைய → புதிய மதிப்புகள் audit-ல் பதிவாகும்.
    மொத்தம் வங்கி UPI தொகையுடனும், கட்டணங்கள் மடங்கு விதிகளுடனும் பொருந்த வேண்டும் — force=true எனில் மட்டும் மீறலாம்."""
    if not _admin(): return jsonify(success=False, message='Admin உள்நுழைவு தேவை'), 401
    j = request.get_json(silent=True) or {}
    reason = str(j.get('reason') or '').strip(); force = bool(j.get('force'))
    if not reason: return jsonify(success=False, message='திருத்தத்திற்கான காரணத்தை உள்ளிடவும்.'), 400
    vals = j.get('values') or {}
    try:
        money = {k: _money(vals.get(k)) for k, _ in EDIT_FIELDS}
        ints = {k: _int(vals.get(k)) for k, _ in EDIT_INTS}
    except ValueError as e:
        return jsonify(success=False, message=str(e)), 400
    total = sum(money.values(), Decimal(0))

    def work(conn):
        with conn.cursor() as c:
            c.execute('SELECT library_name,month_year,status,mode,total_amount,' + ','.join(k for k, _ in EDIT_FIELDS + EDIT_INTS) +
                      ' FROM library_receipts WHERE id=%s FOR UPDATE', (rid,))
            row = c.fetchone()
            if not row: raise ValueError('பதிவு கிடைக்கவில்லை.')
            lib, month, status, mode = row[0], row[1], row[2], row[3]
            if mode == 'usage':
                money_nz = [k for k, v in money.items() if v]
                if money_nz: raise ValueError('இது “பயன்பாடு மட்டும்” பதிவு; வரவுத் தொகை உள்ளிட முடியாது.')
            old = dict(zip([k for k, _ in EDIT_FIELDS + EDIT_INTS], row[5:]))
            if not force:
                if mode != 'usage':
                    c.execute('SELECT COALESCE(sum(amount),0), count(*) FROM receipt_bank_transactions WHERE receipt_id=%s', (rid,))
                    bank, cnt = c.fetchone()
                    if cnt and Decimal(str(bank)) != total:
                        raise ValueError(f'மொத்தம் ₹{_fmt(total)} — வங்கி UPI மொத்தம் ₹{_fmt(bank)} உடன் பொருந்தவில்லை. தொகையைச் சரிசெய்யவும்; வேண்டுமென்றே மாற்றினால் “எச்சரிக்கையை மீறி சேமி” என்பதைத் தேர்ந்து சேமிக்கவும்.')
                    merr = _multiples_error(lib, money['security_amount'], money['patron'], money['chief_patron'], money['donor'])
                    if merr: raise ValueError(merr + ' (வேண்டுமென்றே மாற்றினால் “எச்சரிக்கையை மீறி சேமி” என்பதைத் தேர்க.)')
            viol = _violating_keys(lib, money['security_amount'], money['patron'], money['chief_patron'], money['donor']) if mode != 'usage' else []
            stat = _stat_counts(j.get('stat_counts'), viol)
            changes = []
            for k, label in EDIT_FIELDS + EDIT_INTS:
                new = money.get(k, ints.get(k)); o = Decimal(str(old[k] or 0))
                if Decimal(str(new)) != o: changes.append(f'{label} {_fmt(o)}→{_fmt(new)}')
            if not changes and not any(v is not None for v in stat.values()): raise ValueError('மாற்றம் எதுவும் இல்லை.')
            sets = ','.join(f'{k}=%s' for k, _ in EDIT_FIELDS + EDIT_INTS)
            c.execute(f'UPDATE library_receipts SET {sets}, total_amount=%s, multiples_ok=%s, stat_members=%s, stat_patrons=%s, stat_chief_patrons=%s, stat_donors=%s WHERE id=%s',
                      tuple(money[k] for k, _ in EDIT_FIELDS) + tuple(ints[k] for k, _ in EDIT_INTS) + (total, force, stat['security_amount'], stat['patron'], stat['chief_patron'], stat['donor'], rid))
            _audit(c, 'edit_approved', f'{lib} / {month}: ' + '; '.join(changes) + f'; மொத்தம் {_fmt(row[4])}→{_fmt(total)}; காரணம்: {reason}' + ''.join(f'; புள்ளி விவரம் {STAT_LABELS[k]} = {_fmt(v)}' for k, v in stat.items() if v is not None) + (' [force]' if force else ''))
            return lib, month
    try: lib, month = db.run(work)
    except ValueError as e: return jsonify(success=False, message=str(e)), 400
    except Exception:
        current_app.logger.exception('approved_edit')
        return jsonify(success=False, message='சேமிக்க முடியவில்லை.'), 500
    return jsonify(success=True, message=f'{lib} — {month} பதிவு திருத்தப்பட்டது.', total=float(total))


HEAD_KEY = {name: key for key, name, _ in receipt_numbers.HEADS}
HEAD_COL = {key: col for key, _, col in receipt_numbers.HEADS}


def editSavedReceipt(lib, cid, date, heads):
    """நூலகர்: நிலுவைப் பதிவின் ஒரு ரசீதின் நாள் / இனங்களைத் திருத்துதல். ரசீது எண்ணும் மொத்தத் தொகையும் மாறாது."""
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    lib = str(lib or '').strip()
    def work(conn):
        with conn.cursor() as c:
            c.execute('SELECT 1 FROM libraries WHERE name=%s FOR UPDATE', (lib,))
            c.execute('SELECT series,heads,receipt_id,entry_id,month_year FROM cash_receipts WHERE id=%s AND library_name=%s FOR UPDATE', (int(cid), lib))
            row = c.fetchone()
            if not row or not row[2]: raise ValueError('ரசீது கிடைக்கவில்லை.')
            series, old, rid, eid, month = row
            _check_window(c, lib, month)
            c.execute('SELECT to_jsonb(r) FROM library_receipts r WHERE id=%s FOR UPDATE', (rid,))
            rec = c.fetchone()[0]
            if rec['status'] != 'pending': raise ValueError('ஒப்புதல் பெற்ற பதிவை Admin மட்டுமே திருத்த முடியும்.')
            if not _admin() and any(rec.get(x) is not None for x in STAT_COLS.values()):
                raise ValueError('Admin நிர்ணயித்த புள்ளி விவரம் உள்ளது; Admin-ஐத் தொடர்பு கொள்ளுங்கள்.')
            day = dt.date.fromisoformat(str(date))
            if day > _today(): raise ValueError('ரசீது நாள் இன்றைய நாளுக்குப் பின் இருக்கக் கூடாது.')
            new = {k: int(v) for k, v in dict(heads).items() if k in HEAD_COL and int(v) > 0}
            before = {HEAD_KEY[n]: v for n, v in old.items()}
            if not new or (series == 'L' and set(new) != {'lateFee'}): raise ValueError('இன விவரம் சரியாக இல்லை.')
            if sum(new.values()) != sum(before.values()): raise ValueError('ரசீதின் மொத்தத் தொகையை மாற்ற முடியாது.')
            merr = _multiples_error(lib, new.get('deposit'), new.get('patron'), new.get('chiefPatron'), new.get('donor'), subscription=new.get('subscription'))
            if merr and not _admin(): raise ValueError(merr)
            diff = {HEAD_COL[k]: new.get(k, 0) - before.get(k, 0) for k in set(new) | set(before)}
            for col, d in diff.items():          # col: HEADS-இல் உள்ள நிலையான நெடுவரிசைப் பெயர்
                c.execute(f'UPDATE library_receipts SET {col}=COALESCE({col},0)+%s WHERE id=%s', (d, rid))
            # பின்னர் செய்த செலுத்தலை ரத்து செய்தாலும் இந்தத் திருத்தம் நிலைக்க
            c.execute('SELECT id,prev FROM receipt_entries WHERE receipt_id=%s AND id>%s AND prev IS NOT NULL', (rid, eid))
            for pid, prev in c.fetchall():
                for col, d in diff.items(): prev[col] = float(prev.get(col) or 0) + d
                c.execute('UPDATE receipt_entries SET prev=%s WHERE id=%s', (json.dumps(prev), pid))
            # ரசீது எண் வரிசைப்படியே நாளும் இருக்க வேண்டும் (அதே புத்தகத்தில்)
            c.execute('SELECT 1 FROM cash_receipts o, cash_receipts me WHERE me.id=%s AND o.id<>me.id AND o.library_name=me.library_name AND o.series=me.series '
                      'AND (o.first_no-1)/100=(me.first_no-1)/100 AND ((o.first_no<me.first_no AND o.rdate>%s) OR (o.first_no>me.first_no AND o.rdate<%s))', (int(cid), day, day))
            if c.fetchone(): raise ValueError('ரசீது நாள், முன் / பின் ரசீதுகளின் நாள் வரிசையுடன் பொருந்தவில்லை.')
            names = {receipt_numbers.CASH_NAME[k]: v for k, v in new.items()}
            c.execute('UPDATE cash_receipts SET heads=%s, rdate=%s WHERE id=%s', (json.dumps(names, ensure_ascii=False), day, int(cid)))
    try: db.run(work)
    except ValueError as e: return _fail(str(e))
    except Exception:
        current_app.logger.exception('editSavedReceipt')
        return _fail('திருத்த முடியவில்லை.')
    return {'success': True, 'message': 'ரசீது திருத்தப்பட்டது.'}


def requestReceiptNoChange(lib, cid, new_no, reason):
    if not _can_use(): return _fail('உள்நுழைவு தேவை')
    try: cid, new_no = int(cid), int(new_no)
    except (TypeError, ValueError): return _fail('ரசீது எண் சரியாக இல்லை.')
    reason = str(reason or '').strip()
    if new_no <= 0 or not reason: return _fail('புதிய எண்ணையும் காரணத்தையும் உள்ளிடவும்.')
    row = db.fetch_one('SELECT first_no FROM cash_receipts WHERE id=%s AND library_name=%s AND receipt_id IS NOT NULL', (cid, str(lib or '').strip()))
    if not row: return _fail('ரசீது கிடைக்கவில்லை.')
    if db.fetch_one("SELECT 1 FROM receipt_no_requests WHERE cash_receipt_id=%s AND status='pending'", (cid,)):
        return _fail('இந்த ரசீதுக்கு ஏற்கனவே ஒரு கோரிக்கை நிலுவையில் உள்ளது.')
    db.execute('INSERT INTO receipt_no_requests(cash_receipt_id,old_no,new_no,reason) VALUES(%s,%s,%s,%s)', (cid, row['first_no'], new_no, reason))
    return {'success': True, 'message': 'Admin அனுமதிக்குக் கோரிக்கை அனுப்பப்பட்டது.'}


@receipts.get('/receipts/admin/number-requests')
def number_requests():
    if not _admin(): return jsonify(success=False, message='Admin உள்நுழைவு தேவை'), 401
    rows = db.fetch_all("SELECT q.id,q.old_no,q.new_no,q.reason,c.library_name,c.series,c.month_year FROM receipt_no_requests q "
                        "JOIN cash_receipts c ON c.id=q.cash_receipt_id WHERE q.status='pending' ORDER BY q.id")
    return jsonify(success=True, rows=[dict(r) for r in rows])


@receipts.post('/receipts/admin/number-requests/<int:qid>')
def number_request_decide(qid):
    if not _admin(): return jsonify(success=False, message='Admin உள்நுழைவு தேவை'), 401
    ok = bool((request.get_json(silent=True) or {}).get('approve'))
    def work(conn):
        with conn.cursor() as c:
            c.execute("SELECT q.cash_receipt_id,q.new_no,q.old_no,c.library_name,c.series FROM receipt_no_requests q JOIN cash_receipts c ON c.id=q.cash_receipt_id "
                      "WHERE q.id=%s AND q.status='pending' FOR UPDATE", (qid,))
            row = c.fetchone()
            if not row: raise ValueError('கோரிக்கை கிடைக்கவில்லை.')
            cid, new_no, old_no, lib, series = row
            c.execute('SELECT 1 FROM libraries WHERE name=%s FOR UPDATE', (lib,))
            if ok:
                c.execute('SELECT 1 FROM cash_receipts WHERE library_name=%s AND series=%s AND id<>%s AND first_no<=%s AND last_no>=%s', (lib, series, cid, new_no, new_no))
                if c.fetchone(): raise ValueError(f'ரசீது எண் {new_no} ஏற்கனவே பதிவாகியுள்ளது.')
                c.execute('UPDATE cash_receipts SET first_no=%s,last_no=%s WHERE id=%s', (new_no, new_no, cid))
                _audit(c, 'receipt_no_change', f'{lib}: ரசீது எண் {old_no}→{new_no}')
            c.execute('UPDATE receipt_no_requests SET status=%s,decided_by=%s,decided_at=now() WHERE id=%s',
                      ('approved' if ok else 'rejected', session.get('admin_user', 'Admin'), qid))
    try: db.run(work)
    except ValueError as e: return jsonify(success=False, message=str(e)), 400
    return jsonify(success=True, message='எண் மாற்றப்பட்டது.' if ok else 'கோரிக்கை நிராகரிக்கப்பட்டது.')


def register_rpc(RPC):
    for f in (getReceiptWindow,validatePaymentWithBank,getReceiptStockInfo,saveOrUpdateReceipt,getApprovedReceiptMonths,getReceiptAcknowledgement,getReceiptRules,getReceiptNumberInfo,undoReceiptEntry,editSavedReceipt,requestReceiptNoChange): RPC[f.__name__]=f
