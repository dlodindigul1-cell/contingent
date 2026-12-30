"""நூலக Contingent / வரவினங்கள் — Flask backend (Neon PostgreSQL).

பழைய Google Apps Script function-கள் இங்கே அதே பெயரில், அதே return வடிவில் உள்ளன.
HTML-ல் உள்ள google.script.run அழைப்புகள் (shim மூலம்) /rpc/<பெயர்> க்கு வரும்.
"""
import base64
import calendar
import datetime as dt
import hmac
import os
import re
import time
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

import json
from flask import Flask, Response, jsonify, redirect, request, session, render_template
from flask import send_from_directory
from psycopg2.extras import execute_values

import db
from common import multi_worker_type, in_active_fy
import importer
import receipt_numbers
import mailer
import date_settings
import pdfs
from common import (CLAIM_NUM, CLAIM_TEXT, NEWSPAPER_KEYS, TOTAL_SLOTS, WAGE_MAP, jnum,
                    make_unique_key, snake, to_num, upsert_claim)

BASE = os.path.dirname(os.path.abspath(__file__))
IST = ZoneInfo("Asia/Kolkata")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-secret-change-me")
app.config.update(
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=dt.timedelta(hours=12),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,   # CSV upload அதிகபட்சம் 25 MB
)


def _json_default(o):
    if isinstance(o, Decimal):
        return jnum(o)
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    raise TypeError(f"JSON-ஆக மாற்ற முடியாது: {type(o)}")


app.json.default = _json_default
app.json.ensure_ascii = False

with open(os.path.join(BASE, "templates", "index.html"), encoding="utf-8") as _f:
    INDEX_HTML = _f.read()
ADMIN_PLACEHOLDER = "<?!= JSON.stringify(isAdmin) ?>"

# ------------------------------------------------------------------
#  RPC பதிவேடு
# ------------------------------------------------------------------
RPC = {}


def rpc(fn):
    RPC[fn.__name__] = fn
    return fn


# புதிய அட்டவணைகள் / நெடுவரிசைகளை (schema.sql — மீண்டும் இயக்கலாம்) முதல் request-ல் தானாக உருவாக்கும்
_schema = {"ready": False, "tries": 0}


_LOGO_CACHE = {}


@app.get("/voucher-logo")
def voucher_logo():
    """வவுச்சர் PDF-இல் லோகோ (Drive படம் CORS தடையின்றி இதே தளத்திலிருந்து வழங்கப்படும்)"""
    import urllib.request
    if "img" not in _LOGO_CACHE:
        try:
            url = "https://drive.google.com/thumbnail?id=1AwZy-uxszelJlyda0Kfvv4_CVgEUBayX&sz=w200"
            with urllib.request.urlopen(url, timeout=8) as r:
                _LOGO_CACHE["img"] = (r.read(), r.headers.get_content_type() or "image/png")
        except Exception:
            return Response(status=404)
    data, ctype = _LOGO_CACHE["img"]
    return Response(data, mimetype=ctype, headers={"Cache-Control": "public, max-age=86400"})


@app.before_request
def _ensure_schema():
    if _schema["ready"] or _schema["tries"] >= 3 or request.path == "/healthz":
        return
    _schema["tries"] += 1
    try:
        importer.do_schema()
        _schema["ready"] = True
    except Exception:
        app.logger.warning("schema தானாக இயங்கவில்லை — Admin > நூலகங்கள் > 'அட்டவணைகளை உருவாக்கு' அழுத்தவும்",
                           exc_info=True)


# admin மட்டும் சேமிக்கக்கூடியவை
ADMIN_ONLY = {"getHomeHighlights", "getApprovedExpenseStatement", "getInactiveLibraries", "setLibrariesInactive", "saveNewspaperMasterList", "saveLibraryNewspaperMap", "assignNewspapersToLibraries",
              "saveWageRates", "saveHoliday", "deleteHoliday", "saveDailyWagePermissions",
              "getRegistrationStatus", "getClaimsForApproval", "getClaimForEdit", "adminSaveClaim",
              "approveClaims", "revokeClaimApproval", "deleteClaim", "getExpensePdfRelease", "setExpensePdfRelease", "getEmailChangeRequests", "decideEmailChange",
              "getLateRegistrationPermissions", "grantLateRegistrationPermission", "revokeLateRegistrationPermission",
              "getLateRegistrationLog", "grantVoucherPermission", "revokeVoucherPermission",
              "getLibrarianReport", "getPayCenterExpenseReport", "getYearlySummaryReport",
              "getReportHeads", "getHeadReport",
              "getPaperVendorExpenseReport", "getPaperVendorPaymentReport", "getRentPaymentReport",
              "getLeaveMonth", "saveLeaveEntry", "deleteLeaveEntry",
              "getDirectPdfLibraries", "setDirectPdf"}

# அடுத்த கட்டங்களில் வரும் (இப்போது நட்பான செய்தி மட்டும்)
LATER = {
    "shareContingentBill", "getAvailableMonthsForLibrary",
    "getAvailableMonthsForLibraryAcknowledgement",
    "saveOrUpdateReceipt", "validatePaymentWithBank",
    "sendYearlyExpenseAbstract",
}
LATER_RESULT = {"success": False,
                "message": "இந்த வசதி புதிய அமைப்பில் இன்னும் இணைக்கப்படவில்லை (அடுத்த கட்டத்தில் வரும்)."}


@app.post("/rpc/<name>")
def rpc_call(name):
    args = request.get_json(silent=True)
    if not isinstance(args, list):
        args = []
    if name in ADMIN_ONLY and not session.get("admin"):
        return jsonify({"result": {"success": False,
                                   "message": "Admin அனுமதி தேவை — Admin ஆக உள்நுழையவும்."}})
    fn = RPC.get(name)
    if fn is None:
        if name in LATER:
            return jsonify({"result": LATER_RESULT})
        return jsonify({"__error": "தெரியாத செயல்பாடு: " + name}), 404
    try:
        return jsonify({"result": fn(*args)})
    except Exception:
        app.logger.exception("RPC %s தோல்வி", name)
        return jsonify({"__error": "Server பிழை ஏற்பட்டது. மீண்டும் முயற்சிக்கவும்."})


# ------------------------------------------------------------------
#  நூலகங்கள்
# ------------------------------------------------------------------
DEFAULT_LIB_TYPES = ["மாவட்ட மைய நூலகம்", "முழு நேர கிளை நூலகம்", "கிளை நூலகம்",
                     "ஊர்ப்புற நூலகம்", "பகுதி நேர நூலகம்"]


@rpc
def getLibraryTypes():
    """நூலகப் பட்டியலில் (database) உள்ள வகைகளையே காட்டும் — CSV-ல் உள்ளபடி.
    வழக்கமான வகைகள் முதலில், புதிய வகைகள் பின்னால். Database காலி / பிழை எனில் இயல்பு வகைகள்."""
    try:
        rows = db.fetch_all("SELECT btrim(lib_type) AS t, MIN(id) AS first_id FROM libraries "
                            "WHERE btrim(lib_type) <> '' AND (inactive_from IS NULL OR inactive_from > CURRENT_DATE) AND NOT is_office AND (NOT is_test OR %s) GROUP BY 1 ORDER BY 2",
                            (bool(session.get("tester")),))
    except Exception:
        app.logger.exception("getLibraryTypes")
        rows = []
    found = [r["t"] for r in rows]
    if not found:
        return DEFAULT_LIB_TYPES
    return [t for t in DEFAULT_LIB_TYPES if t in found] + [t for t in found if t not in DEFAULT_LIB_TYPES]


@rpc
def getLibrariesByType(type):
    rows = db.fetch_all("SELECT name FROM libraries WHERE btrim(lib_type) = %s AND (inactive_from IS NULL OR inactive_from > CURRENT_DATE) AND NOT is_office AND (NOT is_test OR %s) ORDER BY id",
                        (str(type).strip(), bool(session.get("tester"))))
    return [r["name"] for r in rows]


@rpc
def getEmailsForLibrary(libraryName):
    row = db.fetch_one("SELECT name, emails FROM libraries WHERE name = %s",
                       (str(libraryName or "").strip(),))
    if not row:
        return {"success": False, "message": "நூலகம் பட்டியலில் கிடைக்கவில்லை"}
    emails = [e.strip() for e in row["emails"].lower().replace(";", ",").split(",") if "@" in e]
    # மின்னஞ்சல் இல்லாவிட்டாலும் நூலகர் உள்நுழையலாம் (பெயர் காட்டப்படும்)
    pend = None
    try:
        pend = db.fetch_one("SELECT new_email FROM email_change_requests WHERE library_name = %s AND status = 'pending' "
                            "ORDER BY id DESC LIMIT 1", (row["name"],))
    except Exception:
        app.logger.exception("email_change_requests படிக்க முடியவில்லை")
    return {"success": True, "library": row["name"], "emails": emails,
            "pendingEmail": pend["new_email"] if pend else ""}


_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _split_emails(text):
    return [e.strip() for e in str(text or "").replace(";", ",").split(",") if "@" in e]


@rpc
def requestEmailChange(libraryName, newEmail):
    """நூலகர் புதிய மின்னஞ்சலைக் கோருதல் — Admin ஏற்கும் வரை எதுவும் மாறாது."""
    name = str(libraryName or "").strip()
    new = str(newEmail or "").strip().lower()
    row = db.fetch_one("SELECT name, emails FROM libraries WHERE name = %s", (name,))
    if not row:
        return {"success": False, "message": "நூலகம் பட்டியலில் கிடைக்கவில்லை."}
    if not _EMAIL_RE.match(new) or len(new) > 120:
        return {"success": False, "message": "சரியான மின்னஞ்சல் முகவரியை இடவும்."}
    if new in [e.lower() for e in _split_emails(row["emails"])]:
        return {"success": False, "message": "இந்த முகவரி ஏற்கனவே பதிவில் உள்ளது."}
    n = db.fetch_one("SELECT COUNT(*) AS n FROM email_change_requests WHERE library_name = %s "
                     "AND requested_at > now() - interval '1 day'", (name,))["n"]
    if n >= 5:
        return {"success": False, "message": "இன்று அனுப்பக்கூடிய கோரிக்கைகளின் எண்ணிக்கை முடிந்தது. நாளை முயலவும்."}
    # ஒரு நூலகத்துக்கு ஒரு நிலுவைக் கோரிக்கை மட்டும் — புதியது பழையதை மாற்றும்
    db.execute("DELETE FROM email_change_requests WHERE library_name = %s AND status = 'pending'", (name,))
    db.execute("INSERT INTO email_change_requests (library_name, new_email) VALUES (%s, %s)", (name, new))
    return {"success": True, "pendingEmail": new,
            "message": "கோரிக்கை அனுப்பப்பட்டது. மாவட்ட நூலக அலுவலகம் அனுமதித்த பிறகு புதிய முகவரிக்கும் அறிக்கைகள் வரும்."}


@rpc
def getEmailChangeRequests():
    rows = db.fetch_all("SELECT r.id, r.library_name, r.new_email, r.status, r.requested_at, r.decided_at, l.emails "
                        "FROM email_change_requests r LEFT JOIN libraries l ON l.name = r.library_name "
                        "WHERE r.status = 'pending' OR r.decided_at > now() - interval '30 days' "
                        "ORDER BY (r.status = 'pending') DESC, COALESCE(r.decided_at, r.requested_at) DESC LIMIT 100")
    fmt = lambda d: d.astimezone(IST).strftime("%d/%m/%Y %H:%M") if d else ""
    return {"success": True, "pending": sum(1 for r in rows if r["status"] == "pending"),
            "rows": [{"id": r["id"], "library": r["library_name"], "newEmail": r["new_email"], "status": r["status"],
                      "requestedAt": fmt(r["requested_at"]), "decidedAt": fmt(r["decided_at"]),
                      "current": r["emails"] or ""} for r in rows]}


@rpc
def decideEmailChange(requestId, approve):
    r = db.fetch_one("SELECT * FROM email_change_requests WHERE id = %s", (int(requestId),))
    if not r or r["status"] != "pending":
        return {"success": False, "message": "இந்தக் கோரிக்கை இப்போது நிலுவையில் இல்லை."}
    if approve:
        lib = db.fetch_one("SELECT emails FROM libraries WHERE name = %s", (r["library_name"],))
        if not lib:
            return {"success": False, "message": "நூலகம் கிடைக்கவில்லை."}
        old = _split_emails(lib["emails"])
        merged = [r["new_email"]] + [e for e in old if e.lower() != r["new_email"].lower()]   # புதியது மேலே; பழையவை அழியாது
        db.execute("UPDATE libraries SET emails = %s WHERE name = %s", (",".join(merged), r["library_name"]))
    db.execute("UPDATE email_change_requests SET status = %s, decided_at = now() WHERE id = %s",
               ("approved" if approve else "rejected", r["id"]))
    return {"success": True, "message": "மின்னஞ்சல் சேர்க்கப்பட்டது." if approve else "கோரிக்கை மறுக்கப்பட்டது."}


@rpc
def getAllLibraryNamesForAdmin():
    return [r["name"] for r in db.fetch_all("SELECT name FROM libraries WHERE NOT is_office AND (inactive_from IS NULL OR inactive_from > CURRENT_DATE) ORDER BY id")]


# ------------------------------------------------------------------
#  காலவரம்புக்கு அப்பால் நூலகர் பதிவு அனுமதி (Admin)
# ------------------------------------------------------------------
@rpc
def getLateRegistrationPermissions(monthYear=None, libraryType=None):
    m = _month_or_now(monthYear)
    typ = str(libraryType or '').strip()
    rows = db.fetch_all(
        "SELECT l.name, l.lib_type, p.granted_at, "
        "EXISTS (SELECT 1 FROM claims c WHERE c.library_name=l.name AND c.month_year=%s) AS registered, "
        "EXISTS (SELECT 1 FROM voucher_download_permissions v WHERE v.library_name=l.name AND v.month_year=%s "
        "        AND v.status='granted') AS voucher "
        "FROM libraries l LEFT JOIN late_registration_permissions p "
        "ON p.library_name=l.name AND p.month_year=%s "
        "WHERE (%s = '' OR btrim(l.lib_type)=%s) AND (l.inactive_from IS NULL OR l.inactive_from > to_date('01/' || %s, 'DD/MM/YYYY')) ORDER BY l.id",
        (m, m, m, typ, typ, m))
    return {"success": True, "month": m, "rows": [
        {"name": r["name"], "type": r["lib_type"], "allowed": r["granted_at"] is not None,
         "registered": bool(r["registered"]), "voucherAllowed": bool(r["voucher"]),
         "grantedAt": r["granted_at"].astimezone(IST).strftime("%d/%m/%Y %H:%M") if r["granted_at"] else ""}
        for r in rows]}


@rpc
def grantLateRegistrationPermission(libraryName, monthYear):
    name = str(libraryName or '').strip(); m = str(monthYear or '').strip()
    if not name or not m:
        return {"success": False, "message": "நூலகம் மற்றும் மாதத்தைத் தேர்ந்தெடுக்கவும்."}
    if not db.fetch_one("SELECT 1 FROM libraries WHERE name=%s", (name,)):
        return {"success": False, "message": "நூலகம் கிடைக்கவில்லை."}
    y, mo = parse_month_year(m)
    if m != "%02d/%d" % (mo, y):
        return {"success": False, "message": "மாத வடிவம் சரியில்லை."}
    who = str(session.get("admin_user") or "Admin")

    def f(conn):
        with conn.cursor() as cur:
            cur.execute("INSERT INTO late_registration_permissions (library_name, month_year, granted_by) VALUES (%s,%s,%s) "
                        "ON CONFLICT (library_name, month_year) DO UPDATE SET granted_by=EXCLUDED.granted_by, granted_at=now()",
                        (name, m, who))
            # முன்பு திறந்திருந்த (granted) வரி இருந்தால் மூடி, புதிய வரி சேர்
            cur.execute("UPDATE late_registration_log SET status='revoked', revoked_at=now() "
                        "WHERE library_name=%s AND month_year=%s AND status='granted'", (name, m))
            cur.execute("INSERT INTO late_registration_log (library_name, month_year, granted_by) VALUES (%s,%s,%s)",
                        (name, m, who))
    db.run(f)
    return {"success": True, "message": name + " நூலகத்திற்கு " + m + " மாதத்திற்கான அனுமதி வழங்கப்பட்டது."}


@rpc
def revokeLateRegistrationPermission(libraryName, monthYear):
    name = str(libraryName or '').strip(); m = str(monthYear or '').strip()

    def f(conn):
        with conn.cursor() as cur:
            cur.execute("DELETE FROM late_registration_permissions WHERE library_name=%s AND month_year=%s", (name, m))
            cur.execute("UPDATE late_registration_log SET status='revoked', revoked_at=now() "
                        "WHERE library_name=%s AND month_year=%s AND status='granted'", (name, m))
    db.run(f)
    return {"success": True}


@rpc
def getLateRegistrationLog(monthYear=None, limit=200):
    """அனுமதி வரலாறு (பதிவு அனுமதி + வவுச்சர் பதிவிறக்க அனுமதி): monthYear காலியெனில் அனைத்து மாதங்களும்."""
    m = str(monthYear or '').strip()
    rows = db.fetch_all(
        "SELECT * FROM ("
        " SELECT library_name, month_year, granted_by, granted_at, status, used_at, revoked_at, 'register' AS kind "
        "   FROM late_registration_log WHERE (%s = '' OR month_year = %s)"
        " UNION ALL "
        " SELECT library_name, month_year, granted_by, granted_at, status, NULL::timestamptz, revoked_at, 'voucher' "
        "   FROM voucher_download_permissions WHERE (%s = '' OR month_year = %s)"
        ") t ORDER BY granted_at DESC LIMIT %s",
        (m, m, m, m, int(limit or 200)))
    fmt = lambda t: t.astimezone(IST).strftime("%d/%m/%Y %H:%M") if t else ""
    return {"success": True, "rows": [
        {"library": r["library_name"], "month": r["month_year"], "by": r["granted_by"], "kind": r["kind"],
         "grantedAt": fmt(r["granted_at"]), "status": r["status"],
         "usedAt": fmt(r["used_at"]), "revokedAt": fmt(r["revoked_at"])} for r in rows]}


# ------------------------------------------------------------------
#  வவுச்சர் PDF பதிவிறக்க அனுமதி (மாதம் 16–20 தேதிகள்; அதற்குப் பின் Admin அனுமதி)
# ------------------------------------------------------------------
@rpc
def getVoucherAccess(libraryName, monthYear):
    """வவுச்சர் PDF பதிவிறக்கலாமா? — சர்வர் தேதி (IST) அடிப்படையில் முடிவு."""
    name = str(libraryName or '').strip(); m = str(monthYear or '').strip()
    if session.get("admin"):
        return {"allowed": True, "reason": "admin"}
    now = dt.datetime.now(IST)
    ds = date_settings.get()
    if m == "%02d/%d" % (now.month, now.year) and ds["vch_from"] <= now.day <= ds["vch_to"]:
        return {"allowed": True, "reason": "window"}
    if db.fetch_one("SELECT 1 FROM voucher_download_permissions WHERE library_name=%s AND month_year=%s AND status='granted'",
                    (name, m)):
        return {"allowed": True, "reason": "permission"}
    # Admin அனுமதியுடன் காலவரம்புக்கு அப்பால் பதிவு செய்த நூலகர் தன் வவுச்சரைப் பெறலாம்
    if db.fetch_one("SELECT 1 FROM late_registration_log WHERE library_name=%s AND month_year=%s AND status='used'",
                    (name, m)):
        return {"allowed": True, "reason": "late-used"}
    return {"allowed": False, "reason": "closed",
            "message": "வவுச்சர் PDF பதிவிறக்கம் ஒவ்வொரு மாதமும் %d முதல் %d ஆம் தேதி வரை மட்டுமே இயலும். "
                       "அதற்குப் பிறகு பதிவிறக்க Admin அனுமதி தேவை." % (ds["vch_from"], ds["vch_to"])}


@rpc
def grantVoucherPermission(libraryName, monthYear):
    name = str(libraryName or '').strip(); m = str(monthYear or '').strip()
    if not name or not m:
        return {"success": False, "message": "நூலகம் மற்றும் மாதத்தைத் தேர்ந்தெடுக்கவும்."}
    if not db.fetch_one("SELECT 1 FROM libraries WHERE name=%s", (name,)):
        return {"success": False, "message": "நூலகம் கிடைக்கவில்லை."}
    y, mo = parse_month_year(m)
    if m != "%02d/%d" % (mo, y):
        return {"success": False, "message": "மாத வடிவம் சரியில்லை."}
    if db.fetch_one("SELECT 1 FROM voucher_download_permissions WHERE library_name=%s AND month_year=%s AND status='granted'",
                    (name, m)):
        return {"success": True, "message": name + " நூலகத்திற்கு ஏற்கனவே வவுச்சர் அனுமதி உள்ளது."}
    db.execute("INSERT INTO voucher_download_permissions (library_name, month_year, granted_by) VALUES (%s,%s,%s)",
               (name, m, str(session.get("admin_user") or "Admin")))
    return {"success": True, "message": name + " நூலகத்திற்கு " + m + " மாத வவுச்சர் பதிவிறக்க அனுமதி வழங்கப்பட்டது."}


@rpc
def revokeVoucherPermission(libraryName, monthYear):
    db.execute("UPDATE voucher_download_permissions SET status='revoked', revoked_at=now() "
               "WHERE library_name=%s AND month_year=%s AND status='granted'",
               (str(libraryName or '').strip(), str(monthYear or '').strip()))
    return {"success": True}


# ------------------------------------------------------------------
#  Contingent பதிவு
# ------------------------------------------------------------------
def _registration_open(month_year):
    """இன்று பதிவுக் காலமா, மேலும் பதிவு நடப்பு மாதத்துக்கா?"""
    now = dt.datetime.now(IST)
    ds = date_settings.get()
    return (ds["reg_from"] <= now.day <= ds["reg_to"]
            and month_year == "%02d/%d" % (now.month, now.year))


@rpc
def getExistingContingentData(libraryName, monthYear):
    row = db.fetch_one("SELECT * FROM claims WHERE library_name = %s AND month_year = %s",
                       (str(libraryName or "").strip(), str(monthYear or "").strip()))
    if not row:
        grant = db.fetch_one("SELECT 1 FROM late_registration_permissions WHERE library_name=%s AND month_year=%s",
                             (str(libraryName or '').strip(), str(monthYear or '').strip()))
        return {"success": False, "lateAuthorized": bool(grant)}
    by_slot = {p["slot"]: p["amount"] for p in
               db.fetch_all("SELECT slot, amount FROM claim_newspapers WHERE claim_id = %s", (row["id"],))}
    data = {}
    for k in CLAIM_TEXT:
        data[k] = row[snake(k)] or ""
    for k in CLAIM_NUM:
        data[k] = jnum(row[snake(k)])
    for i, k in enumerate(NEWSPAPER_KEYS):
        data[k] = jnum(by_slot.get(i + 1, 0))
    data["monthYear"] = row["month_year"]
    data["dailyGuardAmount"] = jnum(row["daily_guard_amount"])
    grant = db.fetch_one("SELECT 1 FROM late_registration_permissions WHERE library_name=%s AND month_year=%s",
                         (str(libraryName or '').strip(), str(monthYear or '').strip()))
    return {"success": True, "rowIndex": row["id"], "data": data,
            "lateAuthorized": bool(grant), "approved": bool(row["approved"]),
            "toiletCleaning": jnum(row["toilet_cleaning_amount"])}


@rpc
def submitOrUpdateContingent(data):
    data = data or {}
    name = str(data.get("libraryName") or "").strip()
    month_year = str(data.get("monthYear") or "").strip()
    if not name or not month_year:
        return {"success": False, "message": "நூலக பெயர் அல்லது மாதம்/வருடம் காலியாக உள்ளது"}

    lib = db.fetch_one("SELECT code FROM libraries WHERE name = %s", (name,))
    if not lib or not (lib["code"] or "").strip():
        return {"success": False, "message": "நூலக குறியீடு கிடைக்கவில்லை: " + name}
    code = lib["code"].strip().upper()
    if _lib_inactive_in(name, month_year):
        return {"success": False, "message": "இந்த நூலகம் %s முதல் செயல்படவில்லை; இந்த மாதத்திற்குப் பதிவு செய்ய இயலாது." % _inactive_date_text(name)}

    late_grant = None
    if not session.get("admin"):
        if not _registration_open(month_year):
            late_grant = db.fetch_one("SELECT 1 FROM late_registration_permissions WHERE library_name=%s AND month_year=%s",
                                      (name, month_year))
            if not late_grant:
                return {"success": False,
                        "message": "பதிவு / திருத்தம் ஒவ்வொரு மாதமும் %d முதல் %d ஆம் தேதி வரை மட்டுமே செய்ய இயலும். காலவரம்புக்கு அப்பால் பதிவு செய்ய Admin அனுமதி தேவை." % (date_settings.get()["reg_from"], date_settings.get()["reg_to"])}
        done = db.fetch_one("SELECT approved FROM claims WHERE unique_key = %s", (make_unique_key(code, month_year),))
        if done and done["approved"]:
            return {"success": False, "message": "இந்த மாதம் ஏற்கனவே அனுமதிக்கப்பட்டுவிட்டது; மாற்ற இயலாது."}

    head = {
        "unique_key": make_unique_key(code, month_year),
        "library_name": name, "library_code": code, "month_year": month_year,
        "login_email": str(data.get("loginEmail") or "").strip(),
        "library_type": str(data.get("libraryType") or "").strip(),
    }
    papers = {i + 1: to_num(data.get(k)) for i, k in enumerate(NEWSPAPER_KEYS)}

    def f(conn):
        with conn.cursor() as cur:
            result = upsert_claim(cur, head, data, papers)
            if late_grant:
                cur.execute("DELETE FROM late_registration_permissions WHERE library_name=%s AND month_year=%s",
                            (name, month_year))
                cur.execute("UPDATE late_registration_log SET status='used', used_at=now() "
                            "WHERE library_name=%s AND month_year=%s AND status='granted'", (name, month_year))
            return result

    claim_id, inserted = db.run(f)
    return {"success": True, "row": claim_id, "action": "created" if inserted else "updated"}



# ------------------------------------------------------------------
#  சில்லறை செலவின மேலாண்மை (Admin): பதிவு நிலை + திருத்தம் + அனுமதி
# ------------------------------------------------------------------
CLAIM_MONEY = ["electricity_bill", "rent_amount", "phone_wifi_amount", "water_tax", "photocopy_amount",
               "bus_amount", "travel_amount", "postal_amount", "register_amount", "stationery_amount",
               "electrical_amount", "consumer_amount", "other_expense1_amount", "other_expense2_amount",
               "daily_guard_amount", "toilet_cleaning_amount"]

# Admin மட்டும் நிரப்பும் தலைப்புகள் (நூலகர் படிவத்தில் வராது): key -> (column, தலைப்பு)
ADMIN_HEADS = {"toiletCleaningAmount": ("toilet_cleaning_amount", "கழிவறை சுத்தம் (₹)"),
               "newspaperTotalAmount": ("newspaper_total_amount", "நாளிதழ்கள் - மொத்தம் (₹)")}
CLAIM_LABELS = {
    "partnerNameTamil": "கூட்டுநர் பெயர்", "partnerDays": "கூட்டுநர் பணிநாட்கள்",
    "staffNameTamil": "நூலகப் பணியாளர் பெயர்", "staffDays": "நூலகப் பணியாளர் பணிநாட்கள்",
    "partTimeStaffName": "பகுதி நேரப் பணியாளர் பெயர்", "partTimeStaffDays": "பகுதி நேரப் பணியாளர் பணிநாட்கள்",
    "electricityBill": "மின் கட்டணம் (₹)", "rentOwnerName": "கட்டட உரிமையாளர்", "rentAmount": "வாடகை (₹)",
    "phoneWifiAmount": "வைஃபை / தொலைபேசி (₹)", "waterTax": "குடிநீர் வரி (₹)", "photocopyAmount": "நகல் செலவினம் (₹)",
    "busPurpose": "பேருந்து - காரணம்", "busDate": "பேருந்து - நாள்", "busAmount": "பேருந்து கட்டணம் (₹)",
    "travelPurpose": "போக்குவரத்து - காரணம்", "travelDate": "போக்குவரத்து - நாள்", "travelAmount": "போக்குவரத்துக் கட்டணம் (₹)",
    "postalAmount": "அஞ்சல் (₹)", "registerItem": "பதிவேடு - விவரம்", "registerAmount": "பதிவேடு (₹)",
    "stationeryItem": "எழுதுபொருள் - விவரம்", "stationeryAmount": "எழுதுபொருள் (₹)",
    "electricalItem": "மின்சாதனம் - விவரம்", "electricalAmount": "மின்சாதனம் (₹)",
    "consumerItem": "நுகர்பொருள் - விவரம்", "consumerAmount": "நுகர்பொருள் (₹)",
    "otherExpense1Desc": "பிற செலவினம் 1 - விவரம்", "otherExpense1Amount": "பிற செலவினம் 1 (₹)",
    "otherExpense2Desc": "பிற செலவினம் 2 - விவரம்", "otherExpense2Amount": "பிற செலவினம் 2 (₹)",
    "dailyGuardAmount": "Night Watchman (₹)",
}


def _lib_active_in(inactive_from, month_year):
    """செயல்படாத நாள் இல்லை, அல்லது அது மாதத் தொடக்கத்துக்குப் பிந்தையது எனில் அந்த மாதத்தில் நூலகம் செயல்படுகிறது."""
    if not inactive_from:
        return True
    y, mo = parse_month_year(month_year)
    return inactive_from > dt.date(y, mo, 1)


def _lib_inactive_in(name, month_year):
    r = db.fetch_one("SELECT inactive_from FROM libraries WHERE name = %s", (name,))
    return bool(r) and not _lib_active_in(r["inactive_from"], month_year)


def _inactive_date_text(name):
    r = db.fetch_one("SELECT inactive_from FROM libraries WHERE name = %s", (name,))
    return r["inactive_from"].strftime("%d/%m/%Y") if r and r["inactive_from"] else ""


# ---- செயல்படாத நூலகங்கள் (Admin) ----
@rpc
def getInactiveLibraries():
    """வகை வாரியாக எல்லா நூலகங்கள் (+ செயல்படாத நாள்)."""
    rows = db.fetch_all("SELECT name, btrim(lib_type) AS lib_type, inactive_from FROM libraries WHERE NOT is_office ORDER BY id")
    return {"success": True, "rows": [{"name": r["name"], "type": r["lib_type"],
                                       "from": r["inactive_from"].isoformat() if r["inactive_from"] else ""} for r in rows]}


@rpc
def setLibrariesInactive(names, fromDate):
    """names: நூலகப் பெயர்கள்; fromDate: 'YYYY-MM-DD' (எந்த நாள் முதல் செயல்படவில்லை). fromDate காலி எனில் மீண்டும் செயல்படுத்தும்."""
    names = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not names:
        return {"success": False, "message": "நூலகங்களைத் தேர்ந்தெடுக்கவும்."}
    d = None
    if str(fromDate or "").strip():
        try:
            d = dt.date.fromisoformat(str(fromDate).strip()[:10])
        except ValueError:
            return {"success": False, "message": "தேதி சரியாக இல்லை."}
    n = db.execute("UPDATE libraries SET inactive_from = %s WHERE name = ANY(%s)", (d, names))
    return {"success": True, "count": n,
            "message": ("%d நூலகங்கள் %s முதல் செயல்படாதவையாகக் குறிக்கப்பட்டன." % (n, d.strftime("%d/%m/%Y"))) if d
            else "%d நூலகங்கள் மீண்டும் செயல்படுத்தப்பட்டன." % n}


def _month_or_now(month_year):
    m = str(month_year or "").strip()
    if len(m) == 7 and m[2] == "/" and m[:2].isdigit() and m[3:].isdigit():
        return m
    now = dt.datetime.now(IST)
    return "%02d/%d" % (now.month, now.year)


def _claim_total(row, paper_sum, rates):
    d = lambda v: Decimal(str(v or 0))
    t = d(paper_sum) + d(row.get("newspaper_total_amount"))
    # தினக்கூலி: பதிவின் போது நிலையாகச் சேமித்த தொகை. (தொகை 0 ஆகவும் நாட்கள் > 0 ஆகவும் இருந்தால் மட்டும்,
    # அதாவது schema புதுப்பிப்புக்கு முந்தைய பதிவு எனில், தற்போதைய விகிதத்தில் கணக்கிடும்)
    for amt_col, days_col, rate_key in (("partner_amount", "partner_days", "partner"),
                                        ("staff_amount", "staff_days", "staff"),
                                        ("part_time_amount", "part_time_staff_days", "partTime")):
        amt = d(row.get(amt_col))
        t += amt if amt else d(row[days_col]) * d(rates.get(rate_key))
    for k in CLAIM_MONEY:
        t += d(row[k])
    return t


@rpc
def getRegistrationStatus(monthYear=None):
    """நடப்பு (அல்லது தேர்ந்த) மாதம்: பதிவு செய்தவர்கள் / செய்யாதவர்கள்"""
    m = _month_or_now(monthYear)
    libs = db.fetch_all("SELECT name, lib_type FROM libraries WHERE NOT is_test AND (inactive_from IS NULL OR inactive_from > to_date('01/' || %s, 'DD/MM/YYYY')) ORDER BY id", (m,))
    done = {r["library_name"] for r in
            db.fetch_all("SELECT DISTINCT library_name FROM claims WHERE month_year = %s", (m,))}
    reg = [{"name": l["name"], "type": l["lib_type"]} for l in libs if l["name"] in done]
    notreg = [{"name": l["name"], "type": l["lib_type"]} for l in libs if l["name"] not in done]
    return {"success": True, "month": m, "registered": reg, "notRegistered": notreg, "total": len(libs)}


# ------------------------------------------------------------------
#  அனுமதிக்கப்பட்ட சில்லறை செலவினம் (நூலகர் பட்டன்) — அனுமதித்த செலவினங்கள் மட்டும்
# ------------------------------------------------------------------
_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _words_below_1000(n):
    out = []
    if n >= 100:
        out.append(_ONES[n // 100] + " Hundred")
        n %= 100
        if n:
            out.append("and")
    if n >= 20:
        out.append(_TENS[n // 10] + ((" " + _ONES[n % 10]) if n % 10 else ""))
    elif n:
        out.append(_ONES[n])
    return " ".join(out)


def amount_in_words(amount):
    """இந்திய முறை (Lakh / Crore): 52941 -> 'Fifty Two Thousand Nine Hundred and Forty One rupees only'"""
    amt = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
    rupees, paise = int(amt), int((amt - int(amt)) * 100)
    parts = []
    for div, name in ((10000000, "Crore"), (100000, "Lakh"), (1000, "Thousand")):
        q, rupees = divmod(rupees, div)
        if q:
            parts.append(_words_below_1000(q) + " " + name)
    if rupees:
        w = _words_below_1000(rupees)
        parts.append(("and " + w) if parts and rupees < 100 else w)
    text = " ".join(parts) or "Zero"
    text += " rupees"
    if paise:
        text += " and " + _words_below_1000(paise) + " paise"
    return text + " only"


PDF_FREE_UPTO = (2026, 10)      # இந்த மாதம் (10/2026) வரை PDF அனுமதி வழக்கம்போல் தானாக உண்டு


def _my_key(my):
    m, y = str(my).strip().split("/")
    return (int(y), int(m))


def _pdf_released(my):
    """இந்த மாதத்து அனுமதிக்கப்பட்ட சில்லறைச் செலவின PDF-ஐ நூலகர் பெறலாமா? (10/2026 வரை ஆம்; பின்னர் Admin அனுமதித்தால் மட்டும்)"""
    try:
        if _my_key(my) <= PDF_FREE_UPTO:
            return True
    except (ValueError, TypeError):
        return False
    try:
        return bool(db.fetch_one("SELECT 1 FROM expense_pdf_release WHERE month_year = %s", (str(my).strip(),)))
    except Exception:
        app.logger.exception("expense_pdf_release படிக்க முடியவில்லை")
        return False


@rpc
def getExpensePdfRelease(monthYear=None):
    m = _month_or_now(monthYear)
    try:
        free = _my_key(m) <= PDF_FREE_UPTO
    except (ValueError, TypeError):
        free = False
    row = None
    if not free:
        row = db.fetch_one("SELECT released_at FROM expense_pdf_release WHERE month_year = %s", (m,))
    return {"success": True, "month": m, "monthLabel": _ta_month_label(m), "free": free,
            "released": free or bool(row),
            "releasedAt": row["released_at"].astimezone(IST).strftime("%d/%m/%Y %H:%M") if row else ""}


@rpc
def setExpensePdfRelease(monthYear, allow):
    m = _month_or_now(monthYear)
    if _my_key(m) <= PDF_FREE_UPTO:
        return {"success": False, "message": "இந்த மாதம் ஏற்கனவே வழக்கம்போல் அனுமதிக்கப்பட்டது."}
    if allow:
        db.execute("INSERT INTO expense_pdf_release (month_year) VALUES (%s) ON CONFLICT (month_year) DO NOTHING", (m,))
    else:
        db.execute("DELETE FROM expense_pdf_release WHERE month_year = %s", (m,))
    return getExpensePdfRelease(m)


@rpc
def getApprovedMonthsForLibrary(libraryName):
    """இந்த நூலகத்தின் அனுமதிக்கப்பட்ட மாதங்கள் (புதியது முதலில்)."""
    rows = db.fetch_all("SELECT month_year FROM claims WHERE library_name = %s AND approved "
                        "ORDER BY substr(month_year, 4, 4) DESC, substr(month_year, 1, 2) DESC",
                        (str(libraryName or "").strip(),))
    months = [r["month_year"] for r in rows if in_active_fy(r["month_year"]) and _pdf_released(r["month_year"])]   # 2026-2027 நிதி ஆண்டு; PDF அனுமதி உள்ளவை மட்டும்
    if not months:
        return {"success": False, "message": "PDF பெற அனுமதிக்கப்பட்ட மாதம் எதுவும் இன்னும் இல்லை. மாவட்ட நூலக அலுவலகம் அனுமதித்த பின் பெறலாம்."}
    return {"success": True, "months": months}


# (தலைப்பு, claims நெடுவரிசை) — Excel வரிசைப்படி; தொகை 0 எனில் அறிக்கையில் வராது
STATEMENT_ITEMS = [
    ("தினக்கூலி பகுதி நேரத் துப்புரவாளர்", "partner_amount"),
    ("தினக்கூலி நூலகர்", "staff_amount"),
    ("தினக்கூலிக் காவலர்", "daily_guard_amount"),
    ("தினக்கூலி பகுதி நேர நூலகர்", "part_time_amount"),
    ("பேருந்து கட்டணம்", "bus_amount"),
    ("எழுது பொருட்கள் வாங்குதல்", "stationery_amount"),
    ("பதிவேடு வாங்குதல்", "register_amount"),
    ("நுகர்பொருள் வாங்குதல்", "consumer_amount"),
    ("மின்சாதனங்கள் வாங்குதல்", "electrical_amount"),
    ("அஞ்சல் செலவினம்", "postal_amount"),
    ("நகலெடுக்கும் கட்டணம்", "photocopy_amount"),
    ("@1", "other_expense1_amount"),
    ("@2", "other_expense2_amount"),
    ("போக்குவரத்து கட்டணம்", "travel_amount"),
    ("குடிநீர் கட்டணம்", "water_tax"),
    ("தொலைபேசி கட்டணம்", "phone_wifi_amount"),
    ("கழிவறை சுத்தம் செய்தல்", "toilet_cleaning_amount"),
]


@rpc
def getApprovedExpenseStatement(libraryName, monthYear):
    """அனுமதிக்கப்பட்ட மாதத்தின் செலவினங்கள் — தொகை உள்ளவை மட்டும் (PDF அறிக்கைக்கு)."""
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()
    row = db.fetch_one("SELECT * FROM claims WHERE library_name = %s AND month_year = %s", (name, my))
    if not row:
        return {"success": False, "message": "இந்த மாதத்துக்குப் பதிவு இல்லை."}
    if not row["approved"]:
        return {"success": False, "message": "இந்த மாதம் இன்னும் அனுமதிக்கப்படவில்லை."}
    rates = getWageRates()
    papers = db.fetch_one("SELECT COALESCE(SUM(amount), 0) AS s FROM claim_newspapers WHERE claim_id = %s", (row["id"],))
    paper_total = Decimal(str(papers["s"] or 0)) + Decimal(str(row["newspaper_total_amount"] or 0))
    d = lambda v: Decimal(str(v or 0))

    def amount_of(col):
        v = d(row.get(col))
        if v == 0 and col in ("partner_amount", "staff_amount", "part_time_amount"):   # பழைய பதிவு (நாட்கள் மட்டும்)
            days_col, rk = {"partner_amount": ("partner_days", "partner"), "staff_amount": ("staff_days", "staff"),
                            "part_time_amount": ("part_time_staff_days", "partTime")}[col]
            v = d(row[days_col]) * d(rates.get(rk))
        return v

    items = []
    def add(desc, v):
        if v and v != 0:
            items.append({"desc": desc, "amount": jnum(v)})
    add("நாளிதழ்கள்", paper_total)
    rent = d(row["rent_amount"])
    add("வாடகை", rent)
    add("மின் கட்டணம்", d(row["electricity_bill"]))
    for title, col in STATEMENT_ITEMS:
        if title == "@1":
            title = (row["other_expense1_desc"] or "").strip() or "பிற செலவினம் 1"
        elif title == "@2":
            title = (row["other_expense2_desc"] or "").strip() or "பிற செலவினம் 2"
        add(title, amount_of(col))
    total = d(row["approved_amount"]) if row["approved_amount"] is not None else sum((Decimal(str(i["amount"])) for i in items), Decimal(0))
    total_ex = total - paper_total - rent
    return {"success": True, "library": row["library_name"], "month": row["month_year"], "items": items,
            "totalExcl": jnum(total_ex), "total": jnum(total), "inWords": amount_in_words(total_ex)}


EMAIL_LIMIT_PER_HOUR = 10     # ஒரு நூலகத்துக்கு மணிக்கு அதிகபட்சம் (வேறொருவர் அஞ்சல் பெட்டியை நிரப்புவதைத் தடுக்க)


def _email_report(libraryName, kind, monthYear, subject, build_pdf, filename, intro):
    """அறிக்கையை PDF ஆக்கி, நூலகத்தின் பதிவு செய்த மின்னஞ்சலுக்கு மட்டும் அனுப்பும்.
    பெறுநர் எப்போதும் database-ல் உள்ள முகவரிகள்; கேட்பவர் மாற்ற முடியாது. தரவு திரைக்கு ஒருபோதும் திரும்பாது."""
    name = str(libraryName or "").strip()
    row = db.fetch_one("SELECT name, emails FROM libraries WHERE name = %s", (name,))
    if not row:
        return {"success": False, "message": "நூலகம் கிடைக்கவில்லை."}
    if _is_direct_pdf(name):
        # Admin "நேரடி PDF" அமைத்த நூலகம் — மின்னஞ்சல் இல்லாமல் நூலகர் திரையிலேயே PDF பெறும்
        if not (session.get("librarian") or session.get("admin")):
            return {"success": False, "message": "உள்நுழைவு தேவை."}
        data = build_pdf()
        if isinstance(data, dict):
            return data
        db.execute("INSERT INTO report_email_log (library_name, kind, month_year, sent_to) VALUES (%s,%s,%s,%s)",
                   (name, kind, monthYear or "", "(நேரடி PDF)"))
        return {"success": True, "direct": True, "filename": filename,
                "pdf": base64.b64encode(data).decode("ascii"), "message": "PDF தயார்."}
    to = mailer.valid_emails(row["emails"])
    if not to:
        return {"success": False, "message": "இந்த நூலகத்துக்கு மின்னஞ்சல் பதிவு இல்லை. மாவட்ட நூலக அலுவலகத்தைத் தொடர்பு கொள்ளவும்."}
    if not mailer.configured():
        return {"success": False, "message": "மின்னஞ்சல் வசதி இன்னும் அமைக்கப்படவில்லை. நிர்வாகியைத் தொடர்பு கொள்ளவும்."}
    used = db.fetch_one("SELECT COUNT(*) AS n FROM report_email_log WHERE library_name = %s AND sent_at > now() - interval '1 hour'", (name,))["n"]
    if used >= EMAIL_LIMIT_PER_HOUR:
        return {"success": False, "message": "ஒரு மணி நேரத்தில் அனுப்பக்கூடிய எண்ணிக்கை முடிந்தது. சிறிது நேரம் கழித்து முயலவும்."}
    data = build_pdf()
    if isinstance(data, dict):            # பிழைச் செய்தி
        return data
    html = ('<div style="font-family:Arial,sans-serif;font-size:15px;color:#1f2937">'
            '<p>வணக்கம்,</p><p>%s</p><p>அறிக்கை PDF ஆக இணைக்கப்பட்டுள்ளது.</p>'
            '<p style="color:#64748b;font-size:12.5px">இந்த மின்னஞ்சல் நூலகத்தின் பதிவு செய்த முகவரிக்கு மட்டும் அனுப்பப்பட்டது. '
            'நீங்கள் இதைக் கோரவில்லை எனில் புறக்கணிக்கவும்.</p>'
            '<p>மாவட்ட நூலக அலுவலகம், திண்டுக்கல்</p></div>') % escape(intro)
    try:
        mailer.send_email(to, subject, html, [(filename, data)])
    except RuntimeError as e:
        app.logger.error("report mail: %s", e)
        return {"success": False, "message": "மின்னஞ்சல் அனுப்ப முடியவில்லை. சிறிது நேரம் கழித்து முயலவும்."}
    db.execute("INSERT INTO report_email_log (library_name, kind, month_year, sent_to) VALUES (%s,%s,%s,%s)",
               (name, kind, monthYear or "", ",".join(to)))
    return {"success": True, "sentTo": [mailer.mask_email(e) for e in to],
            "message": "அறிக்கை %s க்கு அனுப்பப்பட்டது." % ", ".join(mailer.mask_email(e) for e in to)}


@rpc
def emailApprovedExpenseStatement(libraryName, monthYear):
    """அனுமதிக்கப்பட்ட சில்லறைச் செலவினம் PDF -> நூலகத்தின் பதிவு மின்னஞ்சலுக்கு."""
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()
    if not session.get("admin") and not _pdf_released(my):
        return {"success": False, "message": "இந்த மாதத்துக்கான PDF-ஐ மாவட்ட நூலக அலுவலகம் இன்னும் அனுமதிக்கவில்லை. அனுமதித்த பின் பெறலாம்."}

    def build():
        st = getApprovedExpenseStatement(name, my)
        return st if not st.get("success") else pdfs.approved_expense_pdf(st)
    lib = db.fetch_one("SELECT code FROM libraries WHERE name = %s", (name,))
    code = re.sub(r"[^A-Za-z0-9]+", "", (lib or {}).get("code") or "") or "Library"      # கோப்புப் பெயர் ஆங்கிலத்தில்
    fname = "Approved_Expense_%s_%s.pdf" % (code, my.replace("/", "-"))
    return _email_report(name, "approved_expense", my,
                         "அனுமதிக்கப்பட்ட சில்லறைச் செலவினம் — %s — %s" % (name, _ta_month_label(my)),
                         build, fname, "%s நூலகத்தின் %s மாத அனுமதிக்கப்பட்ட சில்லறைச் செலவின அறிக்கை." % (name, _ta_month_label(my)))


def _is_direct_pdf(name):
    try:
        return bool(db.fetch_one("SELECT 1 FROM library_direct_pdf WHERE library_name = %s", (name,)))
    except Exception:
        app.logger.exception("library_direct_pdf படிக்க முடியவில்லை")
        return False


def _file_name(prefix, name, tail):
    lib = db.fetch_one("SELECT code FROM libraries WHERE name = %s", (name,))
    code = re.sub(r"[^A-Za-z0-9]+", "", (lib or {}).get("code") or "") or "Library"      # கோப்புப் பெயர் ஆங்கிலத்தில்
    return "%s_%s_%s.pdf" % (prefix, code, re.sub(r"[^A-Za-z0-9\-]+", "", str(tail)))


@rpc
def emailReceiptAcknowledgement(libraryName, monthYear):
    """2. நூலக வரவுத் தொகைக்கு ஒப்புதல் — ஒப்புகை ரசீது PDF -> நூலகத்தின் பதிவு மின்னஞ்சலுக்கு (அல்லது நேரடி PDF)."""
    import receipts_module as rm
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()

    def build():
        st = rm.getReceiptAcknowledgement(name, my)
        return st if not st.get("success") else pdfs.receipt_ack_pdf(st)
    lab = _ta_month_label(my)
    return _email_report(name, "receipt_ack", my, "நூலக வரவுகள் ஒப்புகை ரசீது — %s — %s" % (name, lab), build,
                         _file_name("Acknowledgement", name, my.replace("/", "-")),
                         "%s நூலகத்தின் %s மாத நூலக வரவுகள் ஒப்புகை ரசீது." % (name, lab))


@rpc
def emailYearlyReceiptAbstract(libraryName):
    """3. நடப்பு ஆண்டு சுருக்கம் – நூலக வரவுகள்."""
    name = str(libraryName or "").strip()

    def build():
        d = getLibraryReceiptYearly(name)
        return d if not d.get("success") else pdfs.yearly_receipt_pdf(d)
    fy = _fy_months(None)[0]
    return _email_report(name, "yearly_receipt", fy, "நடப்பு ஆண்டு சுருக்கம் – நூலக வரவுகள் — %s — %s" % (name, fy), build,
                         _file_name("Yearly_Receipt", name, fy), "%s நூலகத்தின் நடப்பு நிதியாண்டு (%s) நூலக வரவுச் சுருக்கம்." % (name, fy))


@rpc
def emailYearlyExpenseAbstract(libraryName):
    """4. நடப்பு ஆண்டு சுருக்கம் – நூலக செலவுகள்."""
    name = str(libraryName or "").strip()

    def build():
        d = getLibraryYearlyExpense(name)
        return d if not d.get("success") else pdfs.yearly_expense_pdf(d)
    fy = _fy_months(None)[0]
    return _email_report(name, "yearly_expense", fy, "நடப்பு ஆண்டு சுருக்கம் – நூலக செலவுகள் — %s — %s" % (name, fy), build,
                         _file_name("Yearly_Expense", name, fy), "%s நூலகத்தின் நடப்பு நிதியாண்டு (%s) நூலகச் செலவினச் சுருக்கம்." % (name, fy))


@rpc
def emailAuditForm(libraryName, fy, vals, which):
    """5. கடந்த ஆண்டு வரவு-செலவு (தணிக்கைப் படிவம்) — which = 'receipt' (படிவம்) அல்லது 'expense' (செலவினச் சுருக்கம்)."""
    name, fy = str(libraryName or "").strip(), str(fy or "").strip()
    which = "expense" if which == "expense" else "receipt"
    d = getLibraryReceiptYearly(name, fy, True)           # முடிவுற்ற ஆண்டு சரிபார்ப்பு
    if not d.get("success"):
        return d
    if which == "receipt":
        saved = saveAuditReceiptForm(name, fy, vals)       # மதிப்புகளைச் சரிபார்த்துச் சேமித்த பின்னரே PDF
        if not saved.get("success"):
            return saved
        v = vals or {}
        f = {"ob": float(v.get("ob") or 0), "exp": float(v.get("exp") or 0), "bo": int(float(v.get("bo") or 0)),
             "ba": int(float(v.get("ba") or 0)), "bw": int(float(v.get("bw") or 0))}

        def build():
            return pdfs.audit_receipt_pdf(d, f)
        return _email_report(name, "audit_receipt", d["fy"], "தணிக்கைப் படிவம் (வரவு) — %s — %s" % (name, d["fyLabel"]), build,
                             _file_name("Audit_Receipt", name, d["fy"]), "%s நூலகத்தின் %s ஆண்டு தணிக்கைப் படிவம் (வரவு - செலவு சுருக்கம்)." % (name, d["fyLabel"]))

    def build_exp():
        ex = getLibraryYearlyExpense(name, fy[:4] + "-" + fy[7:])
        if not ex.get("success"):
            return {"success": False, "message": "இந்த ஆண்டில் அனுமதிக்கப்பட்ட செலவினப் பதிவுகள் இல்லை."}
        return pdfs.yearly_expense_pdf(ex)
    return _email_report(name, "audit_expense", d["fy"], "கடந்த ஆண்டு செலவினச் சுருக்கம் — %s — %s" % (name, d["fyLabel"]), build_exp,
                         _file_name("Audit_Expense", name, d["fy"]), "%s நூலகத்தின் %s ஆண்டு செலவினச் சுருக்கம்." % (name, d["fyLabel"]))


def _voucher_logo_bytes():
    import urllib.request
    if "img" not in _LOGO_CACHE:
        try:
            url = "https://drive.google.com/thumbnail?id=1AwZy-uxszelJlyda0Kfvv4_CVgEUBayX&sz=w200"
            with urllib.request.urlopen(url, timeout=6) as r:
                _LOGO_CACHE["img"] = (r.read(), r.headers.get_content_type() or "image/png")
        except Exception:
            return None
    return _LOGO_CACHE["img"][0]


def _voucher_dmy(v):
    q = str(v or "").split("-")
    return "%s/%s/%s" % (q[2], q[1], q[0]) if len(q) == 3 else str(v or "")


def _voucher_data(name, my):
    """சேமித்த பதிவிலிருந்து வவுச்சர் வரிகள் (தொகை உள்ளவை மட்டும்)."""
    row = db.fetch_one("SELECT c.*, COALESCE(l.lib_type, c.library_type, '') AS ltype FROM claims c "
                       "LEFT JOIN libraries l ON l.name = c.library_name WHERE c.library_name = %s AND c.month_year = %s", (name, my))
    if not row:
        return None, {"success": False, "message": "இந்த மாதத்துக்குப் பதிவு இல்லை. முதலில் சில்லறைச் செலவினத்தைப் பதிவு செய்யவும்."}
    d = lambda v: Decimal(str(v or 0))
    rates = getWageRates()
    items = []

    def add(text, amt, subs=None, head=None, person=""):
        if d(amt) > 0:
            items.append({"text": text, "amt": float(d(amt)), "subs": subs or [],
                          "head": head or text, "person": person})
    papers = db.fetch_all("SELECT COALESCE(NULLIF(n.name, ''), 'நாளிதழ் ' || cn.slot) AS nm, cn.amount FROM claim_newspapers cn "
                          "LEFT JOIN newspapers n ON n.slot = cn.slot WHERE cn.claim_id = %s AND cn.amount > 0 ORDER BY cn.slot", (row["id"],))
    p_total = sum((d(p["amount"]) for p in papers), Decimal(0)) + d(row["newspaper_total_amount"])
    add("நாளிதழ்கள்", p_total, ["%s - Rs.%.2f" % (p["nm"], float(d(p["amount"]))) for p in papers])

    def wage(amount_col, days_col, rate_key):
        v = d(row.get(amount_col))
        return v if v > 0 else d(row.get(days_col)) * d(rates.get(rate_key))
    t = lambda k: str(row.get(k) or "").strip()
    nd = lambda k: ("%g" % float(d(row.get(k))))
    add("தினக்கூலி கூட்டுநர் - %s - பணிநாள் %s" % (t("partner_name_tamil"), nd("partner_days")), wage("partner_amount", "partner_days", "partner"), head="தினக்கூலி கூட்டுநர்", person=t("partner_name_tamil"))
    add("தினக்கூலி நூலகப் பணியாளர் - %s - பணிநாள் %s" % (t("staff_name_tamil"), nd("staff_days")), wage("staff_amount", "staff_days", "staff"), head="தினக்கூலி நூலகப் பணியாளர்", person=t("staff_name_tamil"))
    add("பகுதி நேர நூலகத் தினக்கூலிப் பணியாளர் - %s - பணிநாள் %s" % (t("part_time_staff_name"), nd("part_time_staff_days")),
        wage("part_time_amount", "part_time_staff_days", "partTime"), head="பகுதி நேர நூலகத் தினக்கூலிப் பணியாளர்", person=t("part_time_staff_name"))
    add("மின் கட்டணம்", row["electricity_bill"])
    add("கட்டட வாடகை - " + t("rent_owner_name"), row["rent_amount"])
    add("வைஃபை / தொலைபேசி கட்டணம்", row["phone_wifi_amount"])
    add("குடிநீர் வரி", row["water_tax"])
    add("நகல் எடுத்த செலவினம்", row["photocopy_amount"])
    add("பேருந்து கட்டணம் - %s அன்று - %s" % (_voucher_dmy(t("bus_date")), t("bus_purpose")), row["bus_amount"])
    add("போக்குவரத்துக் கட்டணம் - %s அன்று - %s" % (_voucher_dmy(t("travel_date")), t("travel_purpose")), row["travel_amount"])
    add("அஞ்சல் செலவினம்", row["postal_amount"])
    add("தினக்கூலி காவலர்", row["daily_guard_amount"])
    add("வாங்கிய பதிவேடு - " + t("register_item"), row["register_amount"])
    add("வாங்கிய எழுதுபொருள் - " + t("stationery_item"), row["stationery_amount"])
    add("வாங்கிய மின்சாதனம் - " + t("electrical_item"), row["electrical_amount"])
    add("வாங்கிய நுகர்பொருள் - " + t("consumer_item"), row["consumer_amount"])
    add(t("other_expense1_desc") or "பிற செலவினம் 1", row["other_expense1_amount"])
    add(t("other_expense2_desc") or "பிற செலவினம் 2", row["other_expense2_amount"])
    add("கழிவறை சுத்தம்", row["toilet_cleaning_amount"])
    if not items:
        return None, {"success": False, "message": "இந்த மாதத்தில் தொகை உள்ள செலவினப் பதிவு இல்லை."}
    mm, yy = my.split("/")
    return {"library": name, "type": row["ltype"], "monthTxt": "%s-%s" % (_TA_MONTHS_HOME[int(mm) - 1], yy),
            "mm": mm, "yy": yy, "items": items, "approved": bool(row["approved"])}, None


@rpc
def emailVoucher(libraryName, monthYear):
    """6. சில்லறைச் செலவினப் பட்டியல் (வவுச்சர்) நகல் -> நூலகத்தின் பதிவு மின்னஞ்சலுக்கு (அல்லது நேரடி PDF)."""
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()
    acc = getVoucherAccess(name, my)                        # மாதம் 16–20 அல்லது Admin அனுமதி
    if not acc.get("allowed"):
        return {"success": False, "message": acc.get("message") or "வவுச்சர் அனுப்ப அனுமதி இல்லை."}

    def build():
        v, err = _voucher_data(name, my)
        if err:
            return err
        if v["approved"] and not session.get("admin"):
            return {"success": False, "message": "இந்த மாதம் அனுமதிக்கப்பட்டுவிட்டது; வவுச்சர் அனுப்ப இயலாது."}
        return pdfs.voucher_pdf(v, _voucher_logo_bytes())
    lab = _ta_month_label(my)
    return _email_report(name, "voucher", my, "சில்லறைச் செலவினப் பட்டியல் — %s — %s" % (name, lab), build,
                         _file_name("Voucher", name, my.replace("/", "-")), "%s நூலகத்தின் %s மாத சில்லறைச் செலவினப் பட்டியல் (வவுச்சர்) நகல்." % (name, lab))


# ---- Admin: நேரடி PDF (மின்னஞ்சல் இல்லாமல் நூலகர் திரையிலேயே PDF) அமைப்பு ----
@rpc
def getDirectPdfLibraries():
    rows = db.fetch_all("SELECT l.name, l.lib_type, l.pay_center, (d.library_name IS NOT NULL) AS direct FROM libraries l "
                        "LEFT JOIN library_direct_pdf d ON d.library_name = l.name WHERE NOT COALESCE(l.is_test, FALSE) ORDER BY l.id")
    return {"success": True, "rows": [{"name": r["name"], "type": r["lib_type"] or "", "payCenter": r["pay_center"] or "",
                                        "direct": bool(r["direct"])} for r in rows]}


@rpc
def setDirectPdf(names, enabled):
    names = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not names:
        return {"success": False, "message": "நூலகத்தைத் தேர்ந்தெடுக்கவும்."}
    valid = [r["name"] for r in db.fetch_all("SELECT name FROM libraries WHERE name = ANY(%s)", (names,))]
    if enabled:
        for n in valid:
            db.execute("INSERT INTO library_direct_pdf (library_name, enabled_by) VALUES (%s,%s) ON CONFLICT (library_name) DO NOTHING",
                       (n, str(session.get("admin_user") or "Admin")))
        return {"success": True, "message": "%d நூலகங்களுக்கு நேரடி PDF இயக்கப்பட்டது." % len(valid)}
    db.execute("DELETE FROM library_direct_pdf WHERE library_name = ANY(%s)", (valid,))
    return {"success": True, "message": "%d நூலகங்களுக்கு நேரடி PDF நிறுத்தப்பட்டது (இனி மின்னஞ்சலுக்கு மட்டும்)." % len(valid)}


_TA_MONTHS_HOME = ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்",
                   "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"]


def _ta_month_label(my):
    try:
        m, y = str(my).split("/")
        return _TA_MONTHS_HOME[int(m) - 1] + " " + y
    except (ValueError, IndexError):
        return str(my or "")


@rpc
def getHomeHighlights(libraryName):
    """முகப்புப் பக்கத் தகவல் பலகைகள்: கடந்த மாத வரவினம் + புள்ளி விவரம் (இடது), அனுமதிக்கப்பட்ட சில்லறைச் செலவினம் (வலது)."""
    name = str(libraryName or "").strip()
    out = {"success": True, "library": name, "receipt": None, "expense": None}
    if not name:
        return out
    now = dt.datetime.now(IST)
    prev = now.replace(day=1) - dt.timedelta(days=1)
    prev_my = "%02d/%d" % (prev.month, prev.year)
    order = "ORDER BY substr(month_year, 4, 4) DESC, substr(month_year, 1, 2) DESC"
    f = lambda v: float(v or 0)

    # ---- இடது: வரவினம் (கடந்த மாதம்; இல்லையெனில் கடைசிப் பதிவு) ----
    try:
        r = db.fetch_one("SELECT * FROM library_receipts WHERE library_name = %s AND month_year = %s", (name, prev_my))
        if not r:
            r = db.fetch_one("SELECT * FROM library_receipts WHERE library_name = %s " + order + " LIMIT 1", (name,))
        if r:
            heads = [("காப்புத் தொகை", "security_amount"), ("ஆண்டுச் சந்தா", "annual_amount"),
                     ("நாளிதழ் விற்பனை", "newspaper_amount"), ("காலதாமதக் கட்டணம்", "late_fee"),
                     ("நூல் அபராதம்", "book_fine"), ("பழைய நூல் விற்பனை", "old_book_sale"),
                     ("புரவலர்", "patron"), ("பெரும்புரவலர்", "chief_patron"),
                     ("கொடையாளர்", "donor"), ("இதர வரவு", "other_income")]
            items = [{"label": t, "amount": f(r.get(c))} for t, c in heads if f(r.get(c)) != 0]
            stats = []
            for t, c in [("உறுப்பினர்", "stat_members"), ("புரவலர்", "stat_patrons"),
                         ("பெரும்புரவலர்", "stat_chief_patrons"), ("கொடையாளர்", "stat_donors"),
                         ("வாசகர் வருகை", "visitors"), ("நூலிரவல்", "issues"),
                         ("நூல் பயன்பாடு", "book_usage"), ("நூல் இருப்பு", "book_stock")]:
                v = r.get(c)
                if v is not None:
                    stats.append({"label": t, "value": int(round(f(v)))})
            out["receipt"] = {"month": r["month_year"], "monthLabel": _ta_month_label(r["month_year"]),
                              "isPrev": r["month_year"] == prev_my, "status": r.get("status") or "",
                              "total": f(r.get("total_amount")), "items": items, "stats": stats}
    except Exception:
        app.logger.exception("getHomeHighlights: வரவினம் படிக்க முடியவில்லை")

    # ---- வலது: அனுமதிக்கப்பட்ட சில்லறைச் செலவினம் (கடந்த மாதம்; இல்லையெனில் கடைசி அனுமதி) ----
    try:
        c = db.fetch_one("SELECT month_year FROM claims WHERE library_name = %s AND month_year = %s AND approved",
                         (name, prev_my))
        if not c:
            c = db.fetch_one("SELECT month_year FROM claims WHERE library_name = %s AND approved " + order + " LIMIT 1", (name,))
        if c:
            st = getApprovedExpenseStatement(name, c["month_year"])
            if st.get("success"):
                out["expense"] = {"month": c["month_year"], "monthLabel": _ta_month_label(c["month_year"]),
                                  "isPrev": c["month_year"] == prev_my, "total": f(st.get("total")),
                                  "items": [{"label": i["desc"], "amount": f(i["amount"])} for i in st.get("items", [])]}
    except Exception:
        app.logger.exception("getHomeHighlights: செலவினம் படிக்க முடியவில்லை")
    return out


@rpc
def getClaimsForApproval(monthYear=None):
    m = _month_or_now(monthYear)
    rates = getWageRates()
    rows = db.fetch_all("SELECT c.*, l.id AS lib_id, COALESCE(l.is_test, FALSE) AS is_test FROM claims c LEFT JOIN libraries l ON l.name = c.library_name "
                        "WHERE c.month_year = %s AND (l.inactive_from IS NULL OR l.inactive_from > to_date('01/' || c.month_year, 'DD/MM/YYYY')) "
                        "ORDER BY l.id NULLS LAST, c.library_name", (m,))
    papers = {}
    for p in db.fetch_all("SELECT claim_id, SUM(amount) AS s FROM claim_newspapers GROUP BY claim_id"):
        papers[p["claim_id"]] = p["s"]
    out = []
    for r in rows:
        tot = (r["approved_amount"] if r["approved"] and r["approved_amount"] is not None
               else _claim_total(r, papers.get(r["id"], 0), rates))
        out.append({"id": r["id"], "name": r["library_name"], "type": r["library_type"],
                    "total": float(tot), "approved": bool(r["approved"]),
                    "approvedAmount": float(r["approved_amount"]) if r["approved_amount"] is not None else None,
                    "approvedAt": r["approved_at"].astimezone(IST).strftime("%d/%m/%Y %H:%M") if r["approved_at"] else "",
                    "test": bool(r["is_test"])})
    real = [x for x in out if not x["test"]]          # சோதனை நூலகம் மொத்தங்களில் சேராது
    return {"success": True, "month": m, "rows": out,
            "approvedTotal": sum(x["approvedAmount"] or 0 for x in real if x["approved"]),
            "grandTotal": sum(x["total"] for x in real)}


@rpc
def getClaimForEdit(claimId):
    row = db.fetch_one("SELECT * FROM claims WHERE id = %s", (claimId,))
    if not row:
        return {"success": False, "message": "பதிவு கிடைக்கவில்லை"}
    names = {n["slot"]: n["name"] for n in db.fetch_all("SELECT slot, name FROM newspapers")}
    paps = db.fetch_all("SELECT slot, amount FROM claim_newspapers WHERE claim_id = %s ORDER BY slot", (claimId,))
    fields = []
    for k in CLAIM_TEXT + CLAIM_NUM:
        v = row[snake(k)]
        fields.append({"key": k, "label": CLAIM_LABELS.get(k, k), "num": k in CLAIM_NUM,
                       "value": jnum(v) if k in CLAIM_NUM else (v or "")})
    extras = [{"key": k, "label": lab, "value": jnum(row[col])} for k, (col, lab) in ADMIN_HEADS.items()]
    return {"success": True, "id": claimId, "library": row["library_name"], "month": row["month_year"],
            "approved": bool(row["approved"]), "fields": fields, "extras": extras,
            "wages": {a: jnum(row[snake(a)]) for _d, a, _r in WAGE_MAP},
            "allPapers": [{"slot": s, "name": n or ("நாளிதழ் " + str(s))} for s, n in sorted(names.items())],
            "papers": [{"slot": p["slot"], "name": names.get(p["slot"]) or ("நாளிதழ் " + str(p["slot"])),
                        "amount": jnum(p["amount"])} for p in paps]}


@rpc
def adminSaveClaim(claimId, data, papers, extra=None):
    row = db.fetch_one("SELECT * FROM claims WHERE id = %s", (claimId,))
    if not row:
        return {"success": False, "message": "பதிவு கிடைக்கவில்லை"}
    if row["approved"]:
        return {"success": False, "message": "இது அனுமதிக்கப்பட்ட பதிவு — மாற்ற, முதலில் '↩ ரத்து' மூலம் அனுமதியை நீக்கவும்."}
    data = data or {}
    head = {"unique_key": row["unique_key"], "library_name": row["library_name"],
            "library_code": row["library_code"], "month_year": row["month_year"],
            "login_email": row["login_email"], "library_type": row["library_type"]}
    pap = {int(k): to_num(v) for k, v in (papers or {}).items()}

    # தினக்கூலி தொகை: நாட்கள் மாறியிருந்தால் மீண்டும் கணக்கிடப்படும் (upsert_claim-ல்);
    # நாட்கள் இல்லாத (Excel-ல் தொகை மட்டும் ஏற்றிய) பதிவின் தொகை அப்படியே இருக்கும்.
    data = dict(data)
    for days_key, amt_key, _r in WAGE_MAP:
        if to_num(data.get(days_key)) <= 0 and to_num(row[snake(days_key)]) <= 0:
            data[amt_key] = row[snake(amt_key)]          # நாட்கள் இல்லை -> இருந்த தொகையைப் பாதுகாக்க
        elif to_num(data.get(days_key)) <= 0:
            data[amt_key] = 0                            # நாட்களை 0 ஆக்கினால் தொகையும் 0

    extra = extra or {}

    def f(conn):
        with conn.cursor() as cur:
            res = upsert_claim(cur, head, data, pap)
            # நாள் மாறாத தினக்கூலிக்கு பதிவின் போது சேமித்த தொகையே (விகிதம் பின்னர் மாறியிருந்தாலும்)
            for days_key, amt_key, _r in WAGE_MAP:
                old_amt = row[snake(amt_key)]
                if old_amt and to_num(data.get(days_key)) == to_num(row[snake(days_key)]):
                    cur.execute(f"UPDATE claims SET {snake(amt_key)} = %s WHERE id = %s", (old_amt, claimId))
            for k, (col, _lab) in ADMIN_HEADS.items():
                if k in extra:
                    cur.execute(f"UPDATE claims SET {col} = %s WHERE id = %s", (to_num(extra[k]), claimId))
            return res
    db.run(f)
    return {"success": True}


@rpc
def approveClaims(claimIds):
    ids = [int(i) for i in (claimIds or [])]
    if not ids:
        return {"success": False, "message": "எதுவும் தேர்ந்தெடுக்கப்படவில்லை"}
    rates = getWageRates()
    rows = db.fetch_all("SELECT * FROM claims WHERE id = ANY(%s)", (ids,))
    papers = {p["claim_id"]: p["s"] for p in
              db.fetch_all("SELECT claim_id, SUM(amount) AS s FROM claim_newspapers WHERE claim_id = ANY(%s) GROUP BY claim_id", (ids,))}
    vals = [(r["id"], _claim_total(r, papers.get(r["id"], 0), rates)) for r in rows]

    def f(conn):
        with conn.cursor() as cur:
            for cid, tot in vals:
                cur.execute("UPDATE claims SET approved = TRUE, approved_at = now(), approved_amount = %s WHERE id = %s",
                            (tot, cid))
    db.run(f)
    return {"success": True, "count": len(vals), "amount": float(sum(t for _, t in vals))}


@rpc
def revokeClaimApproval(claimId):
    db.execute("UPDATE claims SET approved = FALSE, approved_at = NULL, approved_amount = NULL WHERE id = %s", (claimId,))
    return {"success": True}


@rpc
def deleteClaim(claimId):
    """Admin மட்டும்: ஒரு நூலகத்தின் மாதாந்திரச் சில்லறை செலவினப் பதிவை முழுமையாக நீக்கு.
    claim_newspapers அட்டவணையில் ON DELETE CASCADE இருப்பதால் தொடர்புடைய நாளிதழ் வரிகளும் நீங்கும்."""
    row = db.fetch_one("SELECT id, library_name, month_year FROM claims WHERE id = %s", (int(claimId),))
    if not row:
        return {"success": False, "message": "நீக்க வேண்டிய பதிவு கிடைக்கவில்லை."}
    db.execute("DELETE FROM claims WHERE id = %s", (int(claimId),))
    return {"success": True, "library": row["library_name"], "month": row["month_year"]}


# ------------------------------------------------------------------
#  நாளிதழ் (விலை கணக்கு + Active பட்டியல் + Admin)
# ------------------------------------------------------------------
def parse_month_year(month_year):
    """'MM/YYYY' -> (ஆண்டு, மாதம்). தவறு / காலி எனில் இன்றைய மாதம் (IST)."""
    try:
        m, y = str(month_year or "").strip().split("/")
        m, y = int(m), int(y)
        if 1 <= m <= 12 and 2000 <= y <= 2100:
            return y, m
    except ValueError:
        pass
    today = dt.datetime.now(IST).date()
    return today.year, today.month


def month_max_amount(weekday_rate, sunday_rate, specials, year, month):
    """ஒரு நாளிதழின் அந்த மாத அதிகபட்சத் தொகை.
    சிறப்பு விலை நாள் -> சிறப்பு விலை (ஞாயிறாக இருந்தாலும்); இல்லையெனில் ஞாயிறு -> ஞாயிறு விலை;
    மற்ற நாட்கள் -> திங்கள்–சனி விலை.  specials: {date: Decimal}"""
    wd = sun = 0
    total = Decimal(0)
    used = []
    for day in range(1, calendar.monthrange(year, month)[1] + 1):
        d = dt.date(year, month, day)
        if d in specials:
            total += specials[d]
            used.append({"date": d.isoformat(), "price": jnum(specials[d])})
        elif d.weekday() == 6:
            sun += 1
            total += sunday_rate
        else:
            wd += 1
            total += weekday_rate
    return {"total": total, "weekdayDays": wd, "sundayDays": sun, "specials": used}


def _specials_for_month(year, month):
    first = dt.date(year, month, 1)
    last = dt.date(year, month, calendar.monthrange(year, month)[1])
    out = {}
    for r in db.fetch_all("SELECT slot, special_date, price FROM newspaper_special_prices "
                          "WHERE special_date BETWEEN %s AND %s", (first, last)):
        out.setdefault(r["slot"], {})[r["special_date"]] = r["price"]
    return out


@rpc
def getActiveNewspapersForLibrary(libraryName, monthYear=None):
    """நூலகத்திற்கு அனுமதிக்கப்பட்ட நாளிதழ்கள் + அந்த மாதத்தின் அதிகபட்சத் தொகை (maxRate)."""
    year, month = parse_month_year(monthYear)
    rows = db.fetch_all(
        "SELECT n.slot, n.name, n.max_rate, n.weekday_rate, n.sunday_rate FROM libraries l "
        "JOIN library_newspaper_map m ON m.library_id = l.id AND m.active "
        "JOIN newspapers n ON n.slot = m.slot "
        "WHERE l.name = %s AND n.name <> '' ORDER BY n.slot",
        (str(libraryName or "").strip(),))
    specials = _specials_for_month(year, month)
    out = []
    for r in rows:
        sp = specials.get(r["slot"], {})
        item = {"slot": r["slot"], "key": NEWSPAPER_KEYS[r["slot"] - 1], "name": r["name"],
                "weekdayRate": jnum(r["weekday_rate"]), "sundayRate": jnum(r["sunday_rate"])}
        if not r["weekday_rate"] and not r["sunday_rate"] and not sp and r["max_rate"]:
            # இன்னும் நாள்வாரி விலை உள்ளிடப்படாத பழைய பதிவு -> பழைய மாத அதிகபட்சம்
            item.update(maxRate=jnum(r["max_rate"]), weekdayDays=0, sundayDays=0, specials=[], legacy=True)
        else:
            calc = month_max_amount(r["weekday_rate"], r["sunday_rate"], sp, year, month)
            item.update(maxRate=jnum(calc["total"]), weekdayDays=calc["weekdayDays"],
                        sundayDays=calc["sundayDays"], specials=calc["specials"], legacy=False)
        out.append(item)
    return out


@rpc
def getNewspaperAdminMasterList():
    rows = db.fetch_all("SELECT slot, name, max_rate, weekday_rate, sunday_rate FROM newspapers ORDER BY slot")
    sp = {}
    for r in db.fetch_all("SELECT slot, special_date, price FROM newspaper_special_prices "
                          "ORDER BY special_date"):
        sp.setdefault(r["slot"], []).append({"date": r["special_date"].isoformat(), "price": jnum(r["price"])})
    return [{"slot": r["slot"], "name": r["name"], "maxRate": jnum(r["max_rate"]),
             "weekdayRate": jnum(r["weekday_rate"]), "sundayRate": jnum(r["sunday_rate"]),
             "specials": sp.get(r["slot"], [])} for r in rows]


@rpc
def saveNewspaperMasterList(rows):
    items, specials = {}, []
    for r in rows or []:
        try:
            slot = int(r.get("slot"))
        except (TypeError, ValueError):
            continue
        if not 1 <= slot <= TOTAL_SLOTS:
            continue
        items[slot] = (slot, str(r.get("name") or "").strip(),
                       max(to_num(r.get("weekdayRate")), Decimal(0)),
                       max(to_num(r.get("sundayRate")), Decimal(0)))
        seen = set()
        for sp in r.get("specials") or []:
            try:
                d = dt.date.fromisoformat(str(sp.get("date"))[:10])
            except ValueError:
                continue
            if d not in seen:
                seen.add(d)
                specials.append((slot, d, max(to_num(sp.get("price")), Decimal(0))))

    def f(conn):
        if not items:
            return
        with conn.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO newspapers (slot, name, weekday_rate, sunday_rate) VALUES %s "
                "ON CONFLICT (slot) DO UPDATE SET name = EXCLUDED.name, "
                "weekday_rate = EXCLUDED.weekday_rate, sunday_rate = EXCLUDED.sunday_rate",
                list(items.values()))
            # சிறப்பு விலைகள்: அனுப்பப்பட்ட நாளிதழ்களுக்கு முழுவதையும் மாற்றுகிறோம்
            cur.execute("DELETE FROM newspaper_special_prices WHERE slot = ANY(%s)", (list(items),))
            if specials:
                execute_values(cur, "INSERT INTO newspaper_special_prices (slot, special_date, price) VALUES %s",
                               specials)

    db.run(f)
    return {"success": True}


@rpc
def getLibraryNewspaperMapForLibrary(libraryName):
    lib = db.fetch_one("SELECT id FROM libraries WHERE name = %s", (str(libraryName or "").strip(),))
    rows = db.fetch_all("SELECT slot, active FROM library_newspaper_map WHERE library_id = %s",
                        (lib["id"],)) if lib else []
    active = {r["slot"]: r["active"] for r in rows}
    return {"success": True, "found": bool(rows),
            "map": {s: bool(active.get(s, False)) for s in range(1, TOTAL_SLOTS + 1)}}


@rpc
def saveLibraryNewspaperMap(libraryName, activeSlotsArray):
    lib = db.fetch_one("SELECT id FROM libraries WHERE name = %s", (str(libraryName or "").strip(),))
    if not lib:
        return {"success": False, "message": "நூலகம் கிடைக்கவில்லை: " + str(libraryName)}
    flags = [bool(v) for v in (activeSlotsArray or [])][:TOTAL_SLOTS]
    flags += [False] * (TOTAL_SLOTS - len(flags))

    def f(conn):
        with conn.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO library_newspaper_map (library_id, slot, active) VALUES %s "
                "ON CONFLICT (library_id, slot) DO UPDATE SET active = EXCLUDED.active",
                [(lib["id"], i + 1, flags[i]) for i in range(TOTAL_SLOTS)])

    db.run(f)
    return {"success": True}


@rpc
def assignNewspapersToLibraries(slots, libraryNames, allow):
    """பல நாளிதழ் × பல நூலகம்: ஒரே முறையில் அனுமதி கொடுக்க (allow=True) / நீக்க (allow=False).
    தேர்ந்தெடுக்காத மற்ற இணைப்புகள் மாறாது."""
    slot_list = sorted({int(s) for s in (slots or []) if str(s).isdigit() and 1 <= int(s) <= TOTAL_SLOTS})
    names = [str(n).strip() for n in (libraryNames or []) if str(n).strip()]
    if not slot_list or not names:
        return {"success": False, "message": "குறைந்தது ஒரு நாளிதழும் ஒரு நூலகமும் தேர்ந்தெடுக்கவும்."}
    libs = db.fetch_all("SELECT id FROM libraries WHERE name = ANY(%s)", (names,))
    if not libs:
        return {"success": False, "message": "தேர்ந்தெடுத்த நூலகங்கள் கிடைக்கவில்லை."}
    flag = bool(allow)
    rows = [(l["id"], s, flag) for l in libs for s in slot_list]

    def f(conn):
        with conn.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO library_newspaper_map (library_id, slot, active) VALUES %s "
                "ON CONFLICT (library_id, slot) DO UPDATE SET active = EXCLUDED.active",
                rows, page_size=1000)

    db.run(f)
    return {"success": True, "libraries": len(libs), "newspapers": len(slot_list), "allow": flag}


# ------------------------------------------------------------------
#  பணி நாட்கள், வாடகை, தினக்கூலி
# ------------------------------------------------------------------
TAMIL_MONTHS = ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்",
                "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"]


def working_period(today):
    """கடந்த மாதம் 16 -> நடப்பு மாதம் 15."""
    end = dt.date(today.year, today.month, 15)
    py, pm = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    return dt.date(py, pm, 16), end


def period_breakdown(start, end, holidays):
    """வெள்ளி, இரண்டாம் சனி (8-14), அரசு விடுமுறை நீங்கலாக பணி நாட்கள் + விவரம்.
    விடுமுறை வெள்ளி / இரண்டாம் சனியில் வந்தால் ஒரே முறைதான் கழிக்கப்படும்."""
    total = fri = sat2 = hol = work = 0
    d = start
    while d <= end:
        total += 1
        if d.weekday() == 4:
            fri += 1
        elif d.weekday() == 5 and 7 < d.day <= 14:
            sat2 += 1
        elif d in holidays:
            hol += 1
        else:
            work += 1
        d += dt.timedelta(days=1)
    return {"total": total, "fridays": fri, "secondSaturdays": sat2, "holidays": hol, "working": work}


def count_working_days(start, end, holidays):
    return period_breakdown(start, end, holidays)["working"]


def _holiday_set(start, end):
    return {r["holiday_date"] for r in db.fetch_all(
        "SELECT holiday_date FROM holidays WHERE holiday_date BETWEEN %s AND %s", (start, end))}


def _period_text(start, end):
    return f"{TAMIL_MONTHS[start.month - 1]} {start.day} முதல் {TAMIL_MONTHS[end.month - 1]} {end.day} முடிய"


@rpc
def getWorkingDaysCount(libName):
    """பணி நாட்கள் + விடுப்புக்கான ஊதியப் பிடித்தம். விடுப்பு, பணியாளர் விடுப்புப் பதிவுகளிலிருந்து (staff_leave_records)
    நூலக வகை விதிப்படி கணக்கிடப்படும் — விதிகள்: leave_module.leave_deductions. (பழைய மாதாந்திர 'விடுப்பு' CSV இனி பயன்படாது.)"""
    from leave_module import leave_deductions
    start, end = working_period(dt.datetime.now(IST).date())
    holidays = _holiday_set(start, end)
    total = count_working_days(start, end, holidays)
    name = str(libName or "").strip()
    lib = db.fetch_one("SELECT id, lib_type FROM libraries WHERE name = %s", (name,))
    ded = leave_deductions(lib["id"], lib["lib_type"], start, end, holidays) if lib else \
        {"partner": 0.0, "staff": 0.0, "part_time": 0.0, "notes": []}
    return {
        "totalWD": total,
        "partnerLeave": ded["partner"], "staffLeave": ded["staff"], "partTimeLeave": ded["part_time"],
        "partnerLimit": total - ded["partner"],
        "staffLimit": total - ded["staff"],
        "partTimeLimit": total - ded["part_time"],
        "leaveTaken": ded["partner"],
        "notes": ded["notes"],
        "period": _period_text(start, end),
    }


def _leave_month(month):
    m = str(month or "").strip()
    if not re.fullmatch(r"(0[1-9]|1[0-2])/\d{4}", m):
        raise ValueError("மாதத்தைத் தேர்ந்தெடுக்கவும்.")
    return m


def _leave_period(m):
    y, mo = int(m[3:]), int(m[:2])
    py, pm = (y, mo - 1) if mo > 1 else (y - 1, 12)
    return dt.date(py, pm, 16), dt.date(y, mo, 15)


@rpc
def getLeaveMonth(month):
    """தேர்ந்த மாதத்தின் (முந்தைய மாதம் 16 -> அந்த மாதம் 15) நூலகப் பெயர் + விடுப்பு நாட்கள்."""
    try:
        m = _leave_month(month)
    except ValueError as e:
        return {"success": False, "message": str(e)}
    a, b = _leave_period(m)
    rows = db.fetch_all(
        "SELECT l.name, s.leave_days FROM staff_leave_monthly s JOIN libraries l ON l.id = s.library_id "
        "WHERE s.month_year = %s ORDER BY l.id", (m,))
    return {"success": True, "month": m, "from": a.strftime("%d/%m/%Y"), "to": b.strftime("%d/%m/%Y"),
            "rows": [{"name": r["name"], "days": jnum(r["leave_days"])} for r in rows]}


@rpc
def saveLeaveEntry(month, libName, days):
    """புதிதாகச் சேர் / திருத்து (ஒரு நூலகம், ஒரு மாதம்)."""
    try:
        m = _leave_month(month)
        d = Decimal(str(days).strip())
        if not d.is_finite() or d < 0 or d > 31:
            raise ValueError
    except ValueError:
        return {"success": False, "message": "மாதம் / விடுப்பு நாட்கள் (0–31) சரியாக இல்லை."}
    except Exception:
        return {"success": False, "message": "விடுப்பு நாட்கள் சரியாக இல்லை (0–31)."}
    lib = db.fetch_one("SELECT id FROM libraries WHERE name = %s", (str(libName or "").strip(),))
    if not lib:
        return {"success": False, "message": "நூலகப் பட்டியலில் இந்தப் பெயர் இல்லை."}
    db.execute("INSERT INTO staff_leave_monthly (library_id, month_year, leave_days) VALUES (%s,%s,%s) "
               "ON CONFLICT (library_id, month_year) DO UPDATE SET leave_days = EXCLUDED.leave_days",
               (lib["id"], m, d))
    return {"success": True, "message": "சேமிக்கப்பட்டது."}


@rpc
def deleteLeaveEntry(month, libName):
    try:
        m = _leave_month(month)
    except ValueError as e:
        return {"success": False, "message": str(e)}
    db.execute("DELETE FROM staff_leave_monthly WHERE month_year = %s AND library_id = "
               "(SELECT id FROM libraries WHERE name = %s)", (m, str(libName or "").strip()))
    return {"success": True, "message": "நீக்கப்பட்டது."}


@rpc
def getWorkingDaysTable(year):
    """ஒரு ஆண்டின் 12 மாதங்களுக்கான பணி நாட்கள் (கடந்த மாதம் 16 -> அந்த மாதம் 15)."""
    try:
        year = int(year)
    except (TypeError, ValueError):
        year = dt.datetime.now(IST).year
    holidays = _holiday_set(dt.date(year - 1, 12, 16), dt.date(year, 12, 15))
    rows = []
    for m in range(1, 13):
        end = dt.date(year, m, 15)
        start = dt.date(year - 1, 12, 16) if m == 1 else dt.date(year, m - 1, 16)
        b = period_breakdown(start, end, holidays)
        rows.append({"month": m, "label": f"{TAMIL_MONTHS[m - 1]} {year}", "period": _period_text(start, end), **b})
    return rows


# ------------------------------------------------------------------
#  அரசு விடுமுறை நாட்கள் (Admin)
# ------------------------------------------------------------------
@rpc
def getHolidays(year=None):
    try:
        year = int(year)
        rows = db.fetch_all("SELECT holiday_date, name FROM holidays "
                            "WHERE holiday_date BETWEEN %s AND %s ORDER BY holiday_date",
                            (dt.date(year, 1, 1), dt.date(year, 12, 31)))
    except (TypeError, ValueError):
        rows = db.fetch_all("SELECT holiday_date, name FROM holidays ORDER BY holiday_date")
    return [{"date": r["holiday_date"].isoformat(), "name": r["name"]} for r in rows]


@rpc
def saveHoliday(date, name=""):
    try:
        d = dt.date.fromisoformat(str(date)[:10])
    except ValueError:
        return {"success": False, "message": "தேதி சரியில்லை."}
    db.execute("INSERT INTO holidays (holiday_date, name) VALUES (%s, %s) "
               "ON CONFLICT (holiday_date) DO UPDATE SET name = EXCLUDED.name",
               (d, str(name or "").strip()))
    return {"success": True}


@rpc
def deleteHoliday(date):
    try:
        d = dt.date.fromisoformat(str(date)[:10])
    except ValueError:
        return {"success": False, "message": "தேதி சரியில்லை."}
    db.execute("DELETE FROM holidays WHERE holiday_date = %s", (d,))
    return {"success": True}


# ------------------------------------------------------------------
#  தினக்கூலி விகிதங்கள் (Admin உள்ளிடுவது)
# ------------------------------------------------------------------
WAGE_DEFAULTS = {"partner": 75, "staff": 300, "partTime": 100}
WAGE_KIND = {"partner": "partner", "staff": "staff", "partTime": "part_time"}


@rpc
def getWageRates():
    rates = dict(WAGE_DEFAULTS)
    try:
        saved = {r["kind"]: r["rate"] for r in db.fetch_all("SELECT kind, rate FROM wage_rates")}
    except Exception:
        app.logger.exception("getWageRates")
        saved = {}
    for key, kind in WAGE_KIND.items():
        if kind in saved:
            rates[key] = jnum(saved[kind])
    return rates


@rpc
def saveWageRates(rates):
    rows = []
    for key, kind in WAGE_KIND.items():
        if rates and key in rates and str(rates[key]).strip() != "":
            v = to_num(rates[key])
            if v < 0:
                return {"success": False, "message": "தொகை எதிர்மறையாக இருக்கக்கூடாது."}
            rows.append((kind, v))
    if not rows:
        return {"success": False, "message": "தொகை உள்ளிடவும்."}

    def f(conn):
        with conn.cursor() as cur:
            execute_values(cur, "INSERT INTO wage_rates (kind, rate) VALUES %s "
                                "ON CONFLICT (kind) DO UPDATE SET rate = EXCLUDED.rate", rows)

    db.run(f)
    return {"success": True, "rates": getWageRates()}


@rpc
def getNameSuggestions(libraryName):
    """இந்த நூலகத்தின் முந்தைய மாதப் பதிவுகளில் உள்ள பெயர்கள் (புதியவை முதலில்) — டைப் செய்யும்போது suggestion ஆகக் காட்ட."""
    lib = str(libraryName or "").strip()
    cols = {"partnerNameTamil": "partner_name_tamil", "staffNameTamil": "staff_name_tamil",
            "partTimeStaffName": "part_time_staff_name", "rentOwnerName": "rent_owner_name"}
    out = {k: [] for k in cols}
    if not lib:
        return {"success": True, "names": out}
    rows = db.fetch_all(
        "SELECT partner_name_tamil, staff_name_tamil, part_time_staff_name, rent_owner_name "
        "FROM claims WHERE library_name = %s ORDER BY id DESC LIMIT 60", (lib,))
    for r in rows:
        for k, c in cols.items():
            v = (r[c] or "").strip()
            if v and v not in out[k]:
                out[k].append(v)
    rent = db.fetch_one(
        "SELECT r.owner_name FROM rent r JOIN libraries l ON l.id = r.library_id WHERE l.name = %s", (lib,))
    if rent and (rent["owner_name"] or "").strip() and rent["owner_name"].strip() not in out["rentOwnerName"]:
        out["rentOwnerName"].append(rent["owner_name"].strip())
    return {"success": True, "names": out}


@rpc
def getRentDetailsForLibrary(libraryName):
    row = db.fetch_one(
        "SELECT r.owner_name, r.amount FROM rent r JOIN libraries l ON l.id = r.library_id "
        "WHERE l.name = %s", (str(libraryName or "").strip(),))
    if not row:
        return {"success": False}
    return {"success": True, "ownerName": row["owner_name"], "rentAmount": jnum(row["amount"])}


@rpc
def isDailyWagePermissionAllowed(libraryName):
    row = db.fetch_one(
        "SELECT d.workers, l.lib_type FROM daily_wage_permission d JOIN libraries l ON l.id = d.library_id "
        "WHERE l.name = %s", (str(libraryName or "").strip(),))
    w = int(row["workers"]) if row and multi_worker_type(row["lib_type"]) else 1
    return {"success": True, "allowed": bool(row), "workers": w}


@rpc
def getDailyWagePermissionsAdmin():
    """Admin: எல்லா நூலகங்களும் + அனுமதி உள்ளதா + அனுமதிக்கப்பட்ட பணியாளர் எண்ணிக்கை"""
    rows = db.fetch_all(
        "SELECT l.name, l.lib_type, d.workers FROM libraries l "
        "LEFT JOIN daily_wage_permission d ON d.library_id = l.id WHERE NOT l.is_office ORDER BY l.id")
    return [{"name": r["name"], "type": r["lib_type"], "allowed": r["workers"] is not None,
             "multi": multi_worker_type(r["lib_type"]),
             "workers": int(r["workers"]) if r["workers"] is not None and multi_worker_type(r["lib_type"]) else 1}
            for r in rows]


@rpc
def saveDailyWagePermissions(rows):
    libs = {r["name"]: (r["id"], multi_worker_type(r["lib_type"]))
            for r in db.fetch_all("SELECT id, name, lib_type FROM libraries WHERE NOT is_office")}
    allow, deny = [], []
    for r in rows or []:
        found = libs.get(str(r.get("name") or "").strip())
        if not found:
            continue
        lid, multi = found
        if r.get("allowed"):
            try:
                w = min(max(int(r.get("workers") or 1), 1), 20) if multi else 1
            except (TypeError, ValueError):
                w = 1
            allow.append((lid, w))
        else:
            deny.append(lid)

    def f(conn):
        with conn.cursor() as cur:
            if deny:
                cur.execute("DELETE FROM daily_wage_permission WHERE library_id = ANY(%s)", (deny,))
            if allow:
                execute_values(cur, "INSERT INTO daily_wage_permission (library_id, workers) VALUES %s "
                               "ON CONFLICT (library_id) DO UPDATE SET workers = EXCLUDED.workers", allow)

    db.run(f)
    return {"success": True, "allowed": len(allow)}


# ------------------------------------------------------------------
#  அறிக்கைகள் (Admin): அனுமதிக்கப்பட்ட பதிவுகளிலிருந்து மட்டும்
# ------------------------------------------------------------------
# (key, தலைப்பு) — அறிக்கை 2 மற்றும் ஆண்டுச் சுருக்கத்தின் நெடுவரிசைகள்
REPORT_COLS = [
    ("papers", "நாளிதழ்கள்"), ("rent", "வாடகை"), ("electricity", "மின் கட்டணம்"),
    ("partner", "தினக்கூலி பகுதி நேரத் துப்புரவாளர்"), ("staff", "தினக்கூலி நூலகர்"),
    ("guard", "தினக்கூலிக் காவலர்"), ("part_time", "தினக்கூலி பகுதி நேர நூலகர்"),
    ("bus", "பேருந்து கட்டணம்"), ("stationery", "எழுது பொருட்கள்"), ("register", "பதிவேடு"),
    ("consumer", "நுகர்பொருள்"), ("electrical", "மின்சாதனங்கள்"), ("postal", "அஞ்சல்"),
    ("copy", "நகலெடுக்கும் கட்டணம்"), ("other1", "பிற செலவினம் 1"), ("other2", "பிற செலவினம் 2"),
    ("petty", "சில்லறை செலவினம்"),      # பார்வைக்கு மட்டும்: பேருந்து கட்டணம் முதல் பிற செலவினம் 2 வரை — மொத்தத்தில் சேராது
    ("travel", "போக்குவரத்து"),
    ("water", "குடிநீர்"), ("phone", "தொலைபேசி"), ("toilet", "கழிவறை சுத்தம்"),
]
# சில்லறை செலவினத்தில் அடங்கும் தலைப்புகள் (பேருந்து கட்டணம் → பிற செலவினம் 2)
PETTY_KEYS = ("bus", "stationery", "register", "consumer", "electrical", "postal", "copy", "other1", "other2")
LIB_TYPE_ORDER = ["மாவட்ட மைய நூலகம்", "முழு நேர கிளை நூலகம்", "கிளை நூலகம்",
                  "ஊர்ப்புற நூலகம்", "பகுதி நேர நூலகம்"]
NO_PAYCENTER = "ஊதிய மையம் குறிப்பிடப்படவில்லை"
MONTH_NAMES_TA = ["ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்",
                  "நவம்பர்", "டிசம்பர்", "ஜனவரி", "பிப்ரவரி", "மார்ச்"]


def _claim_parts(row, paper_total, rates):
    """ஒரு claim-ன் தலைப்பு வாரியான தொகைகள் + மொத்தம் (அனுமதித் தொகை இருந்தால் அதுவே மொத்தம்)."""
    d = lambda v: Decimal(str(v or 0))

    def wage(col, days_col, rk):
        v = d(row.get(col))
        return v if v else d(row.get(days_col)) * d(rates.get(rk))

    p = {
        "papers": d(paper_total), "rent": d(row.get("rent_amount")),
        "electricity": d(row.get("electricity_bill")),
        "partner": wage("partner_amount", "partner_days", "partner"),
        "staff": wage("staff_amount", "staff_days", "staff"),
        "guard": d(row.get("daily_guard_amount")),
        "part_time": wage("part_time_amount", "part_time_staff_days", "partTime"),
        "bus": d(row.get("bus_amount")), "stationery": d(row.get("stationery_amount")),
        "register": d(row.get("register_amount")), "consumer": d(row.get("consumer_amount")),
        "electrical": d(row.get("electrical_amount")), "postal": d(row.get("postal_amount")),
        "copy": d(row.get("photocopy_amount")),
        "other1": d(row.get("other_expense1_amount")), "other2": d(row.get("other_expense2_amount")),
        "travel": d(row.get("travel_amount")), "water": d(row.get("water_tax")),
        "phone": d(row.get("phone_wifi_amount")), "toilet": d(row.get("toilet_cleaning_amount")),
    }
    total = d(row["approved_amount"]) if row.get("approved_amount") is not None else sum(p.values(), Decimal(0))
    p["petty"] = sum((p[k] for k in PETTY_KEYS), Decimal(0))     # மொத்தம் கணக்கிட்ட பின்பே சேர்க்கப்படுகிறது (இரட்டிப்பாகாது)
    return p, total


def _approved_claims(month_years, library_name=None):
    """கொடுத்த மாதங்களின் அனுமதிக்கப்பட்ட claims — [(row, parts, total)] (ஊதிய மையத்துடன்).
    library_name கொடுத்தால் அந்த நூலகத்தின் பதிவுகள் மட்டும்."""
    my = list(month_years)
    sql = ("SELECT c.*, COALESCE(btrim(l.pay_center), '') AS pc, l.id AS lib_id, COALESCE(l.lib_type, c.library_type, '') AS ltype "
           "FROM claims c LEFT JOIN libraries l ON l.name = c.library_name "
           "WHERE c.approved AND c.month_year = ANY(%s) "
           "AND (l.inactive_from IS NULL OR l.inactive_from > to_date('01/' || c.month_year, 'DD/MM/YYYY'))")
    args = [my]
    if library_name:
        sql += " AND c.library_name = %s"
        args.append(library_name)
    else:
        sql += " AND NOT COALESCE(l.is_test, FALSE)"      # சோதனை நூலகம் எந்த அறிக்கையிலும் வராது
    rows = db.fetch_all(sql, tuple(args))
    ids = [r["id"] for r in rows]
    papers = {}
    if ids:
        papers = {p["claim_id"]: p["s"] for p in db.fetch_all(
            "SELECT claim_id, SUM(amount) AS s FROM claim_newspapers WHERE claim_id = ANY(%s) GROUP BY claim_id", (ids,))}
    rates = getWageRates()
    out = []
    for r in rows:
        pt = Decimal(str(papers.get(r["id"]) or 0)) + Decimal(str(r["newspaper_total_amount"] or 0))
        parts, total = _claim_parts(r, pt, rates)
        out.append((r, parts, total))
    return out


def _zero_parts():
    return {k: Decimal(0) for k, _ in REPORT_COLS}


def _add_parts(acc, parts, total):
    for k, _ in REPORT_COLS:
        acc["vals"][k] += parts[k]
    acc["total"] += total


def _row_json(label, acc):
    net = acc["total"] - acc["vals"]["papers"] - acc["vals"]["rent"]      # மொத்தம் − நாளிதழ்கள் − வாடகை (நூலகர் அறிக்கையின் அதே கணக்கு)
    return {"label": label, "vals": [jnum(acc["vals"][k]) for k, _ in REPORT_COLS], "net": jnum(net), "total": jnum(acc["total"])}


def _drop_zero_cols(rows, totals):
    """தலைப்பு (நெடுவரிசை) முழுவதும் தொகை 0 எனில் அதை அறிக்கையிலிருந்து நீக்கும் (திரை · PDF · Excel)."""
    keep = [i for i in range(len(REPORT_COLS)) if any(r["vals"][i] != 0 for r in rows) or totals["vals"][i] != 0]
    cols = [{"key": REPORT_COLS[i][0], "title": REPORT_COLS[i][1]} for i in keep]
    for r in rows + [totals]:
        r["vals"] = [r["vals"][i] for i in keep]
    return cols


def _valid_my(m):
    m = str(m or "").strip()
    return m if (len(m) == 7 and m[2] == "/" and m[:2].isdigit() and m[3:].isdigit() and 1 <= int(m[:2]) <= 12) else ""


def _month_label(my):
    mm, yy = int(my[:2]), my[3:]
    return "%s %s" % (MONTH_NAMES_TA[(mm - 4) % 12], yy)


@rpc
def getLibrarianReport(payCenter, monthYear):
    """அறிக்கை 1: ஊதிய மைய நூலகர் அறிக்கை — நூலகம் வாரியாக (நாளிதழ் / வாடகை நீங்கலாக) அனுமதித் தொகை."""
    pc, my = str(payCenter or "").strip(), _valid_my(monthYear)
    if not pc:
        return {"success": False, "message": "ஊதிய மையத்தைத் தேர்ந்தெடுக்கவும்."}
    if not my:
        return {"success": False, "message": "மாதத்தைத் தேர்ந்தெடுக்கவும்."}
    if pc == NO_PAYCENTER:
        libs = db.fetch_all("SELECT id, name, lib_type FROM libraries WHERE NOT is_test AND btrim(pay_center) = '' AND (inactive_from IS NULL OR inactive_from > to_date('01/' || %s, 'DD/MM/YYYY')) ORDER BY id", (my,))
    else:
        libs = db.fetch_all("SELECT id, name, lib_type FROM libraries WHERE NOT is_test AND btrim(pay_center) = %s AND (inactive_from IS NULL OR inactive_from > to_date('01/' || %s, 'DD/MM/YYYY')) ORDER BY id", (pc, my))
    net = {}
    for r, parts, total in _approved_claims([my]):
        net[r["library_name"]] = net.get(r["library_name"], Decimal(0)) + total - parts["papers"] - parts["rent"]

    def rank(l):
        t = (l["lib_type"] or "").strip()
        return LIB_TYPE_ORDER.index(t) if t in LIB_TYPE_ORDER else len(LIB_TYPE_ORDER)
    libs = sorted(libs, key=lambda l: (rank(l), l["id"]))     # ஒரே வகைக்குள் நூலகப் பட்டியல் (id) வரிசை
    rows, grand = [], Decimal(0)
    for i, l in enumerate(libs, 1):
        amt = net.get(l["name"], Decimal(0))
        grand += amt
        rows.append({"no": i, "name": l["name"], "type": (l["lib_type"] or "").strip(), "amount": jnum(amt)})
    return {"success": True, "payCenter": pc, "month": my, "rows": rows,
            "total": jnum(grand), "inWords": amount_in_words(grand)}


HEAD_DAYS = {"partner": "partner_days", "staff": "staff_days", "part_time": "part_time_staff_days"}


@rpc
def getReportHeads():
    return {"success": True, "heads": [{"key": k, "title": t} for k, t in REPORT_COLS]}


@rpc
def getHeadReport(mode, period, head):
    """அறிக்கை 19: ஒரு தலைப்பின் செலவினம் — மாதம் அல்லது நிதியாண்டு, நூலகம் வாரியாக."""
    titles = dict(REPORT_COLS)
    if head not in titles:
        return {"success": False, "message": "தலைப்பைத் தேர்ந்தெடுக்கவும்."}
    if mode == "year":
        period, months = _fy_months(period)
    else:
        mode, period = "month", _valid_my(period)
        if not period:
            return {"success": False, "message": "மாதத்தைத் தேர்ந்தெடுக்கவும்."}
        months = [period]
    libs = {}
    for r, parts, _total in _approved_claims(months):
        if not parts[head]:
            continue
        x = libs.setdefault(r["library_name"], {"name": r["library_name"], "pc": r["pc"] or NO_PAYCENTER,
                                                "type": (r["ltype"] or "").strip(), "id": r["lib_id"] or 0,
                                                "days": Decimal(0), "vals": [Decimal(0)] * len(months)})
        x["vals"][months.index(r["month_year"])] += parts[head]
        if head in HEAD_DAYS:
            x["days"] += Decimal(str(r[HEAD_DAYS[head]] or 0))
    order = _paycenter_names()

    def rank(x):
        return (order.index(x["pc"]) if x["pc"] in order else len(order),
                LIB_TYPE_ORDER.index(x["type"]) if x["type"] in LIB_TYPE_ORDER else len(LIB_TYPE_ORDER), x["id"])
    rows, totals = [], [Decimal(0)] * len(months)
    for i, x in enumerate(sorted(libs.values(), key=rank), 1):
        totals = [a + b for a, b in zip(totals, x["vals"])]
        rows.append({"no": i, "name": x["name"], "payCenter": x["pc"], "days": jnum(x["days"]),
                     "vals": [jnum(v) for v in x["vals"]], "total": jnum(sum(x["vals"], Decimal(0)))})
    return {"success": True, "mode": mode, "period": period, "head": head, "title": titles[head],
            "months": months, "showDays": head in HEAD_DAYS, "rows": rows,
            "totals": [jnum(v) for v in totals], "total": jnum(sum(totals, Decimal(0)))}


def _paycenter_names():
    return [r["name"] for r in db.fetch_all("SELECT name FROM pay_centers ORDER BY id")]


@rpc
def getPayCenterExpenseReport(monthYear):
    """அறிக்கை 2: ஊதிய மையங்கள் வாரியாகச் செலவினம் (தேர்ந்த மாதம்)."""
    my = _valid_my(monthYear)
    if not my:
        return {"success": False, "message": "மாதத்தைத் தேர்ந்தெடுக்கவும்."}
    names = _paycenter_names()
    acc = {n: {"vals": _zero_parts(), "total": Decimal(0)} for n in names}
    unknown = {"vals": _zero_parts(), "total": Decimal(0)}
    has_unknown = False
    for r, parts, total in _approved_claims([my]):
        if r["pc"] in acc:
            _add_parts(acc[r["pc"]], parts, total)
        else:
            _add_parts(unknown, parts, total)
            has_unknown = True
    rows = [_row_json(n, acc[n]) for n in names]
    if has_unknown:
        rows.append(_row_json(NO_PAYCENTER, unknown))
    grand = {"vals": _zero_parts(), "total": Decimal(0)}
    for a in list(acc.values()) + ([unknown] if has_unknown else []):
        for k, _ in REPORT_COLS:
            grand["vals"][k] += a["vals"][k]
        grand["total"] += a["total"]
    totals = _row_json("மொத்தம்", grand)
    cols = _drop_zero_cols(rows, totals)
    return {"success": True, "month": my, "cols": cols, "rows": rows, "totals": totals}


def _fy_months(fy):
    """'2026-27' -> ['04/2026', ..., '03/2027']; தவறெனில் நடப்பு நிதியாண்டு."""
    fy = str(fy or "").strip()
    try:
        y = int(fy[:4])
        if len(fy) != 7 or fy[4] != "-" or int(fy[5:]) != (y + 1) % 100:
            raise ValueError
    except ValueError:
        now = dt.datetime.now(IST)
        y = now.year if now.month >= 4 else now.year - 1
    return "%d-%02d" % (y, (y + 1) % 100), ["%02d/%d" % (m, y if m >= 4 else y + 1) for m in (4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2, 3)]


@rpc
def getYearlySummaryReport(fy):
    """ஆண்டுச் சுருக்கம்: நிதியாண்டு (ஏப்ரல்–மார்ச்) மாதம் வாரியாக, எல்லா ஊதிய மையங்களின் கூட்டு."""
    fy_label, months = _fy_months(fy)
    acc = {m: {"vals": _zero_parts(), "total": Decimal(0)} for m in months}
    for r, parts, total in _approved_claims(months):
        _add_parts(acc[r["month_year"]], parts, total)
    grand = {"vals": _zero_parts(), "total": Decimal(0)}
    for a in acc.values():
        for k, _ in REPORT_COLS:
            grand["vals"][k] += a["vals"][k]
        grand["total"] += a["total"]
    rows = [_row_json(_month_label(m), acc[m]) for m in months]
    totals = _row_json("ஆண்டு மொத்தம்", grand)
    cols = _drop_zero_cols(rows, totals)
    return {"success": True, "fy": fy_label, "cols": cols, "rows": rows, "totals": totals}


# நூலகர் உள்நுழைவு › 4. நடப்பு ஆண்டு சுருக்கம் – நூலக செலவுகள் (தலைப்புகள் — தொகை உள்ளவை மட்டும் காட்டப்படும்)
LIB_YEAR_COLS = [
    ("papers", "நாளிதழ்கள்"), ("rent", "வாடகை"), ("electricity", "மின் கட்டணம்"),
    ("partner", "தினக்கூலி பகுதிநேரத் துப்புரவாளர்"), ("staff", "தினக்கூலி நூலகர்"),
    ("guard", "தினக்கூலிக் காவலர்"), ("part_time", "தினக்கூலி பகுதிநேர நூலகர்"),
    ("bus", "பேருந்து கட்டணம்"), ("stationery", "எழுது பொருட்கள் வாங்குதல்"),
    ("register", "பதிவேடு வாங்குதல்"), ("consumer", "நுகர்பொருள் வாங்குதல்"),
    ("electrical", "மின்சாதனங்கள் வாங்குதல்"), ("postal", "அஞ்சல் செலவினம்"),
    ("copy", "நகலெடுக்கும் கட்டணம்"), ("other1", "பிற செலவினங்கள் 1"), ("other2", "பிற செலவினங்கள் 2"),
    ("travel", "போக்குவரத்து கட்டணம்"), ("water", "குடிநீர் கட்டணம்"),
    ("phone", "தொலைபேசி கட்டணம்"), ("toilet", "கழிவறை சுத்தம் செய்தல்"),
]


@rpc
def getLibraryYearlyExpense(libraryName, fy=None):
    """ஒரு நூலகத்தின் நடப்பு நிதியாண்டு செலவினச் சுருக்கம் — மாத வாரியாக; அனுமதிக்கப்பட்ட பதிவுகள் மட்டும்;
    ஆண்டு முழுதும் தொகை இல்லாத தலைப்புகள் காட்டப்படாது."""
    name = str(libraryName or "").strip()
    if not name:
        return {"success": False, "message": "நூலக பெயர் கிடைக்கவில்லை."}
    fy_label, months = _fy_months(fy)
    by_month = {}
    for r, parts, total in _approved_claims(months, name):
        a = by_month.setdefault(r["month_year"], {"vals": _zero_parts(), "total": Decimal(0)})
        _add_parts(a, parts, total)
    if not by_month:
        return {"success": False, "message": "நடப்பு நிதியாண்டில் (%s) அனுமதிக்கப்பட்ட செலவினப் பதிவுகள் இல்லை." % fy_label}

    keys = [k for k, _ in LIB_YEAR_COLS if any(by_month[m]["vals"][k] != 0 for m in by_month)]
    cols = [{"key": k, "title": t} for k, t in LIB_YEAR_COLS if k in keys]
    rows, grand_vals, grand_net, grand_total = [], {k: Decimal(0) for k in keys}, Decimal(0), Decimal(0)
    for m in months:                                   # ஏப்ரல் → மார்ச் வரிசை
        a = by_month.get(m)
        if not a:
            continue
        net = a["total"] - a["vals"]["papers"] - a["vals"]["rent"]      # மொத்தம் − நாளிதழ்கள் − வாடகை
        rows.append({"label": "%s-%s" % (m[:2], m[5:]), "vals": [jnum(a["vals"][k]) for k in keys],
                     "net": jnum(net), "total": jnum(a["total"])})
        for k in keys:
            grand_vals[k] += a["vals"][k]
        grand_net += net
        grand_total += a["total"]
    return {"success": True, "library": name, "fy": fy_label, "cols": cols, "rows": rows,
            "totals": {"label": "மொத்தம்", "vals": [jnum(grand_vals[k]) for k in keys],
                       "net": jnum(grand_net), "total": jnum(grand_total)}}


# ------------------------------------------------------------------
#  நூலகர் உள்நுழைவு › 3. நடப்பு ஆண்டு சுருக்கம் – நூலக வரவுகள்  /  5. கடந்த ஆண்டு வரவு-செலவு (தணிக்கைப் படிவம்)
#  ஒப்புதல் பெற்ற வரவுப் பதிவுகள் மட்டும்; ஆண்டு முழுதும் தொகை இல்லாத இனங்கள் காட்டப்படாது.
# ------------------------------------------------------------------
_EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
# (தலைப்பு, library_receipts நெடுவரிசை) — தணிக்கை மாதிரிப் படிவத்தின் தலைப்புகள்
RECEIPT_YEAR_COLS = [("காப்புத் தொகை", "security_amount"), ("சந்தாத் தொகை", "annual_amount"),
                     ("காலதாமதக் கட்டணம்", "late_fee"), ("நூல் விலைப் பிடித்தம்", "book_fine"),
                     ("பழைய பத்திரிக்கை விற்பனை", "newspaper_amount"), ("பழைய நூல்கள் விற்பனை", "old_book_sale"),
                     ("புரவலர் தொகை", "patron"), ("பெரும்புரவலர் தொகை", "chief_patron"),
                     ("கொடையாளர் தொகை", "donor"), ("இதர வரவுகள்", "other_income")]
AUDIT_FIRST_FY = 2024          # முதல் தணிக்கை ஆண்டு 2024-2025


def _completed_fy_start():
    """முடிவுற்ற கடைசி நிதியாண்டின் தொடக்க ஆண்டு (எ.கா. நவம்பர் 2026 -> 2025)."""
    now = dt.datetime.now(IST)
    return (now.year if now.month >= 4 else now.year - 1) - 1


@rpc
def getLibraryReceiptYearly(libraryName, fy=None, audit=False):
    """ஒரு நூலகத்தின் நிதியாண்டு வரவுச் சுருக்கம் (ஒப்புதல் பெற்ற வரவுகள்).
    audit=False: நடப்பு நிதியாண்டு (அல்லது fy), பதிவுள்ள மாதங்கள் மட்டும்.
    audit=True : முடிவுற்ற நிதியாண்டு மட்டும்; 12 மாதங்களும்; அலுவலக வரவு (சில்லறைச் செலவின அனுமதித் தொகை) சேர்த்து."""
    name = str(libraryName or "").strip()
    if not name:
        return {"success": False, "message": "நூலக பெயர் கிடைக்கவில்லை."}
    if audit:
        try:
            y = int(str(fy)[:4])
            ok = len(str(fy)) == 9 and int(str(fy)[5:]) == y + 1
        except ValueError:
            ok = False
        if not ok or not (AUDIT_FIRST_FY <= y <= _completed_fy_start()):
            return {"success": False, "message": "முடிவுற்ற நிதியாண்டுகளுக்கு மட்டுமே தணிக்கைப் படிவம் பெற முடியும்."}
        fy = "%d-%02d" % (y, (y + 1) % 100)
    fy_label, months = _fy_months(fy)
    fy_full = "%s-%d" % (fy_label[:4], int(fy_label[:4]) + 1)
    by = {}
    for r in db.fetch_all("SELECT * FROM library_receipts WHERE library_name = %s AND status = 'approved' "
                          "AND mode = 'income' AND month_year = ANY(%s)", (name, months)):
        by[r["month_year"]] = r
    if not by and not audit:
        return {"success": False, "message": "நடப்பு நிதியாண்டில் (%s) ஒப்புதல் பெற்ற வரவுப் பதிவுகள் இல்லை." % fy_full}
    cols = [(t, c) for t, c in RECEIPT_YEAR_COLS if any(Decimal(str(r[c] or 0)) != 0 for r in by.values())]
    rows, gv, gt = [], [Decimal(0)] * len(cols), Decimal(0)
    for m in months:
        r = by.get(m)
        if not r and not audit:
            continue
        vals = [Decimal(str((r[c] if r else 0) or 0)) for _, c in cols]
        tot = Decimal(str((r["total_amount"] if r else 0) or 0))
        mm, yy = int(m[:2]), m[5:]
        rows.append({"label": m, "vals": [jnum(v) for v in vals], "total": jnum(tot)})
        gv = [a + b for a, b in zip(gv, vals)]
        gt += tot
    out = {"success": True, "library": name, "fy": fy_label, "fyLabel": fy_full,
           "cols": [{"title": t} for t, _ in cols], "rows": rows,
           "totals": {"vals": [jnum(v) for v in gv], "total": jnum(gt)}}
    if audit:
        office = sum((t for _, _, t in _approved_claims(months, name)), Decimal(0))
        out["officeReceipts"] = jnum(office)
        sv = db.fetch_one("SELECT * FROM audit_receipt_forms WHERE library_name = %s AND fy = %s", (name, fy_label))
        out["saved"] = None if not sv else {
            "ob": jnum(sv["opening_balance"]), "exp": jnum(sv["expense"]),
            "bo": sv["book_opening"], "ba": sv["book_added"], "bw": sv["book_withdrawn"]}
    return out


@rpc
def saveAuditReceiptForm(libraryName, fy, data):
    """தணிக்கைப் படிவ விவரங்களைச் சேமிக்கும் (நூலகம் + நிதியாண்டுக்கு ஒரு பதிவு; மீண்டும் சேமித்தால் புதுப்பிக்கும்)."""
    d = getLibraryReceiptYearly(libraryName, fy, True)
    if not d.get("success"):
        return d
    data = data or {}
    try:
        ob, exp = Decimal(str(data.get("ob") or 0)), Decimal(str(data.get("exp") or 0))
        bo, ba, bw = (int(float(data.get(k) or 0)) for k in ("bo", "ba", "bw"))
    except (ValueError, ArithmeticError):
        return {"success": False, "message": "எண் மதிப்புகள் சரியாக இல்லை."}
    if min(ob, exp, bo, ba, bw) < 0:
        return {"success": False, "message": "எதிர் மதிப்புகள் அனுமதிக்கப்படாது."}
    total = ob + Decimal(str(d["officeReceipts"])) + Decimal(str(d["totals"]["total"]))
    if exp > total:
        return {"success": False, "message": "செலவுத் தொகை, மொத்த வரவை (%s) விடக் கூடுதலாக இருக்கக் கூடாது." % jnum(total)}
    if bw > bo + ba:
        return {"success": False, "message": "விலகல் எண்ணிக்கை, ஆரம்ப இருப்பு + சேர்க்கையை விடக் கூடுதலாக இருக்கக் கூடாது."}
    db.execute("INSERT INTO audit_receipt_forms (library_name, fy, opening_balance, expense, book_opening, book_added, "
               "book_withdrawn, saved_by, saved_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s, now()) "
               "ON CONFLICT (library_name, fy) DO UPDATE SET opening_balance = EXCLUDED.opening_balance, "
               "expense = EXCLUDED.expense, book_opening = EXCLUDED.book_opening, book_added = EXCLUDED.book_added, "
               "book_withdrawn = EXCLUDED.book_withdrawn, saved_by = EXCLUDED.saved_by, saved_at = now()",
               (d["library"], d["fy"], ob, exp, bo, ba, bw, session.get("admin_user") or d["library"]))
    return {"success": True, "message": "சேமிக்கப்பட்டது."}


# ------------------------------------------------------------------
#  Vendor சார்ந்த அறிக்கைகள் — நாளிதழ் / வாடகைத் தொகையை vendor-க்கு நேரடியாகச் செலுத்த (அனுமதிக்கப்பட்ட பதிவுகள் மட்டும்)
# ------------------------------------------------------------------
VENDOR_MISSING = {"success": False, "message": "Vendor அட்டவணை இன்னும் உருவாகவில்லை. Render-ஐ மீண்டும் தொடங்கி (Restart) முயலவும்."}


def _vendor_map(kind):
    """{library_id: [vendor, ...]}"""
    by = {}
    for v in db.fetch_all("SELECT id, library_id, vendor_code, name, rent_share FROM vendors WHERE kind = %s ORDER BY library_id, id", (kind,)):
        by.setdefault(v["library_id"], []).append(v)
    return by


def _lib_order():
    def rank(t):
        t = (t or "").strip()
        return LIB_TYPE_ORDER.index(t) if t in LIB_TYPE_ORDER else len(LIB_TYPE_ORDER)
    return {l["id"]: (rank(l["lib_type"]), l["id"]) for l in db.fetch_all("SELECT id, lib_type FROM libraries")}


def _month_libs(my, field):
    """தேர்ந்த மாதத்தில் அனுமதிக்கப்பட்ட, தொகை > 0 உள்ள நூலகங்கள் (வகை, id வரிசையில்): [{lib_id, name, amount}]"""
    acc = {}
    for r, parts, total in _approved_claims([my]):
        key = r.get("lib_id") if r.get("lib_id") is not None else "n:" + r["library_name"]
        d = acc.setdefault(key, {"lib_id": r.get("lib_id"), "name": r["library_name"], "amount": Decimal(0)})
        d["amount"] += parts[field]
    order = _lib_order()
    last = (len(LIB_TYPE_ORDER) + 1, 10 ** 9)
    return sorted((d for d in acc.values() if d["amount"] > 0), key=lambda d: order.get(d["lib_id"], last))


def _split_amount(amount, weights):
    """தொகையை எடைகளின்படி பிரிக்கும் (கூட்டுத்தொகை சரியாக அமையும்; எடை இல்லையெனில் சமம்)."""
    n, tot = len(weights), sum(weights)
    if tot <= 0:
        weights, tot = [Decimal(1)] * n, Decimal(n)
    shares, acc = [], Decimal(0)
    for i, w in enumerate(weights):
        s = (amount - acc) if i == n - 1 else (amount * w / tot).quantize(Decimal("0.01"))
        shares.append(s)
        acc += s
    return shares


def _vendor_report_base(monthYear):
    my = _valid_my(monthYear)
    return my, (None if my else {"success": False, "message": "மாதத்தைத் தேர்ந்தெடுக்கவும்."})


@rpc
def getPaperVendorExpenseReport(monthYear):
    """அறிக்கை: நூலகங்கள் வாரியாக நாளிதழ்கள் வாங்குதல் செலவினம் (நூலகம் · vendor · code · தொகை)."""
    my, err = _vendor_report_base(monthYear)
    if err:
        return err
    try:
        vend = _vendor_map("paper")
    except Exception:
        return VENDOR_MISSING
    rows, grand, missing = [], Decimal(0), []
    for i, d in enumerate(_month_libs(my, "papers"), 1):
        vs = vend.get(d["lib_id"], [])
        if not vs:
            missing.append(d["name"])
        rows.append({"no": i, "library": d["name"], "vendor": " / ".join(v["name"] for v in vs),
                     "code": " / ".join(v["vendor_code"] for v in vs), "amount": jnum(d["amount"]),
                     "vendors": [{"id": v["id"], "name": v["name"], "code": v["vendor_code"]} for v in vs]})
        grand += d["amount"]
    return {"success": True, "month": my, "rows": rows, "total": jnum(grand), "inWords": amount_in_words(grand),
            "missing": missing, "notes": []}


@rpc
def getPaperVendorPaymentReport(monthYear):
    """அறிக்கை: நாளிதழ்கள் vendor-க்குத் தொகை செலுத்துதல் (ஒரு vendor-இன் எல்லா நூலகங்களும் கூட்டப்படும்)."""
    my, err = _vendor_report_base(monthYear)
    if err:
        return err
    try:
        vend = _vendor_map("paper")
    except Exception:
        return VENDOR_MISSING
    agg, unassigned, missing, multi = {}, Decimal(0), [], []
    for d in _month_libs(my, "papers"):
        vs = vend.get(d["lib_id"], [])
        if not vs:
            unassigned += d["amount"]
            missing.append(d["name"])
            continue
        if len(vs) > 1:
            multi.append(d["name"])
        for v, share in zip(vs, _split_amount(d["amount"], [Decimal(1)] * len(vs))):
            a = agg.setdefault(v["vendor_code"], {"vendor": v["name"], "code": v["vendor_code"], "amount": Decimal(0),
                                                  "vendors": [{"id": v["id"], "name": v["name"], "code": v["vendor_code"]}]})
            a["amount"] += share
    rows = [dict(a, no=0) for _, a in sorted(agg.items())]
    if unassigned > 0:
        rows.append({"no": 0, "vendor": "Vendor விவரம் இல்லாத நூலகங்கள்", "code": "", "amount": unassigned})
    grand = sum((r["amount"] for r in rows), Decimal(0))
    for i, r in enumerate(rows, 1):
        r["no"], r["amount"] = i, jnum(r["amount"])
    notes = []
    if multi:
        notes.append("ஒன்றுக்கு மேற்பட்ட நாளிதழ் vendor உள்ள நூலகங்கள் (தொகை சமமாகப் பிரிக்கப்பட்டது): " + ", ".join(multi))
    return {"success": True, "month": my, "rows": rows, "total": jnum(grand), "inWords": amount_in_words(grand),
            "missing": missing, "notes": notes}


@rpc
def getRentPaymentReport(monthYear):
    """அறிக்கை: வாடகை செலுத்துதல் (நூலகம் · vendor · code · தொகை). ஒரு நூலகத்துக்கு 2 vendor இருந்தால் வாடகை சமமாகப் பிரியும்."""
    my, err = _vendor_report_base(monthYear)
    if err:
        return err
    try:
        vend = _vendor_map("rent")
    except Exception:
        return VENDOR_MISSING
    rows, grand, missing = [], Decimal(0), []
    n = 0
    for d in _month_libs(my, "rent"):
        vs = vend.get(d["lib_id"], [])
        if not vs:
            missing.append(d["name"])
            n += 1
            rows.append({"no": n, "library": d["name"], "vendor": "", "code": "", "amount": jnum(d["amount"])})
            grand += d["amount"]
            continue
        for v, share in zip(vs, _split_amount(d["amount"], [Decimal(1)] * len(vs))):
            n += 1
            rows.append({"no": n, "library": d["name"], "vendor": v["name"], "code": v["vendor_code"], "amount": jnum(share),
                         "vendors": [{"id": v["id"], "name": v["name"], "code": v["vendor_code"]}]})
            grand += share
    return {"success": True, "month": my, "rows": rows, "total": jnum(grand), "inWords": amount_in_words(grand),
            "missing": missing, "notes": []}


# Excel பதிவிறக்கத்துக்கான அமைப்பு
VENDOR_REPORTS = {
    "papervendor": {"fn": getPaperVendorExpenseReport, "sheet": "நாளிதழ் செலவினம்", "file": "Paper_Expense_Libraries",
                    "title": "நூலகங்கள் வாரியாக நாளிதழ்கள் வாங்குதல் செலவினம்",
                    "heads": ["நூலகத்தின் பெயர்", "Vendor பெயர்", "Vendor Code", "நாளிதழ் தொகை (₹)"],
                    "keys": ["library", "vendor", "code", "amount"], "widths": [8, 44, 36, 20, 20]},
    "paperpay": {"fn": getPaperVendorPaymentReport, "sheet": "நாளிதழ் Vendor தொகை", "file": "Paper_Vendor_Payment",
                 "title": "நாளிதழ்கள் Vendor-க்கு தொகை செலுத்துதல்",
                 "heads": ["Vendor பெயர்", "Vendor Code", "தொகை (₹)"],
                 "keys": ["vendor", "code", "amount"], "widths": [8, 48, 22, 20]},
    "rentpay": {"fn": getRentPaymentReport, "sheet": "வாடகை செலுத்துதல்", "file": "Rent_Payment",
                "title": "வாடகை செலுத்துதல்",
                "heads": ["நூலகத்தின் பெயர்", "Vendor பெயர்", "Vendor Code", "தொகை (₹)"],
                "keys": ["library", "vendor", "code", "amount"], "widths": [8, 44, 36, 20, 20]},
}


@app.get("/admin/report/<kind>.xlsx")
def admin_report_xlsx(kind):
    """அறிக்கை Excel பதிவிறக்கம் (திரையில் உள்ள அதே தரவு)."""
    denied = admin_required_json()
    if denied:
        return denied
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter

    a = request.args
    if kind == "librarian":
        data = getLibrarianReport(a.get("payCenter", ""), a.get("month", ""))
    elif kind == "paycenter":
        data = getPayCenterExpenseReport(a.get("month", ""))
    elif kind == "yearly":
        data = getYearlySummaryReport(a.get("fy", ""))
    elif kind == "head":
        data = getHeadReport(a.get("mode", ""), a.get("period", ""), a.get("head", ""))
    elif kind in VENDOR_REPORTS:
        data = VENDOR_REPORTS[kind]["fn"](a.get("month", ""))
    else:
        return jsonify({"success": False, "message": "தெரியாத அறிக்கை"}), 404
    if not data.get("success"):
        return jsonify(data), 400

    wb = Workbook()
    ws = wb.active
    bold = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="E8EFF9")
    thin = Side(style="thin", color="000000")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    money = "#,##0.00"

    def title(text, ncols, row, size=12):
        ws.cell(row=row, column=1, value=text).font = Font(bold=True, size=size)
        ws.cell(row=row, column=1).alignment = Alignment(horizontal="center")
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncols)

    if kind == "librarian":
        ws.title = "நூலகர் அறிக்கை"
        title("ஊதிய மையம்: " + data["payCenter"], 3, 1, 13)
        title("மாதம்: " + data["month"], 3, 2, 12)
        for c, h in enumerate(["வ.எண்.", "நூலகத்தின் பெயர்", "மொத்தத் தொகை (₹)"], 1):
            x = ws.cell(row=4, column=c, value=h); x.font = bold; x.fill = head_fill; x.alignment = center; x.border = box
        r = 5
        for row in data["rows"]:
            vals = [row["no"], row["name"], row["amount"]]
            for c, v in enumerate(vals, 1):
                x = ws.cell(row=r, column=c, value=v); x.border = box
                if c == 3: x.number_format = money
                if c == 1: x.alignment = Alignment(horizontal="center")
            r += 1
        ws.cell(row=r, column=2, value="மொத்தம்").font = bold
        t = ws.cell(row=r, column=3, value=data["total"]); t.font = bold; t.number_format = money
        for c in (1, 2, 3): ws.cell(row=r, column=c).border = box
        ws.cell(row=r + 2, column=1, value="In Words: " + data["inWords"])
        for c, w in enumerate([9, 48, 22], 1): ws.column_dimensions[get_column_letter(c)].width = w
        fname = "Librarian_Report_%s_%s.xlsx" % (data["payCenter"], data["month"].replace("/", "-"))
    elif kind == "head":
        yr = data["mode"] == "year"
        lead = ["வ.எண்."] + ([] if yr else ["ஊதிய மையம்"]) + ["நூலகத்தின் பெயர்"] + (["பணிநாட்கள்"] if data["showDays"] else [])
        heads = lead + (data["months"] + ["மொத்தம்"] if yr else ["தொகை (₹)"])
        n = len(heads)
        ws.title = "தலைப்பு வாரி"
        title("திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு", n, 1, 14)
        title(data["title"] + " — செலவின அறிக்கை", n, 2, 12)
        title(("நிதியாண்டு: " if yr else "மாதம்: ") + data["period"], n, 3, 12)
        for c, h in enumerate(heads, 1):
            x = ws.cell(row=5, column=c, value=h); x.font = bold; x.fill = head_fill; x.alignment = center; x.border = box
        r = 6
        for row in data["rows"]:
            vals = [row["no"]] + ([] if yr else [row["payCenter"]]) + [row["name"]] + ([row["days"]] if data["showDays"] else [])
            vals += row["vals"] + ([row["total"]] if yr else [])
            for c, v in enumerate(vals, 1):
                x = ws.cell(row=r, column=c, value=v); x.border = box
                if c > len(lead): x.number_format = money
            r += 1
        vals = ["", "மொத்தம்"] + [""] * (len(lead) - 2) + data["totals"] + ([data["total"]] if yr else [])
        for c, v in enumerate(vals, 1):
            x = ws.cell(row=r, column=c, value=v); x.font = bold; x.border = box; x.fill = head_fill
            if c > len(lead): x.number_format = money
        for c, h in enumerate(heads, 1):
            ws.column_dimensions[get_column_letter(c)].width = 8 if c == 1 else 40 if h == "நூலகத்தின் பெயர்" else 18
        ws.page_setup.orientation = "landscape" if yr else "portrait"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        fname = "Head_Report_%s_%s.xlsx" % (data["title"], data["period"].replace("/", "-"))
    elif kind in VENDOR_REPORTS:
        spec = VENDOR_REPORTS[kind]
        ws.title = spec["sheet"]
        ncols = len(spec["heads"]) + 1
        title("திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு", ncols, 1, 14)
        title(spec["title"], ncols, 2, 12)
        title("மாதம்: " + data["month"], ncols, 3, 12)
        for c, h in enumerate(["வ.எண்."] + spec["heads"], 1):
            x = ws.cell(row=5, column=c, value=h); x.font = bold; x.fill = head_fill; x.alignment = center; x.border = box
        r = 6
        for row in data["rows"]:
            for c, v in enumerate([row["no"]] + [row[k] for k in spec["keys"]], 1):
                x = ws.cell(row=r, column=c, value=v); x.border = box
                if c == 1: x.alignment = Alignment(horizontal="center")
                if c == ncols: x.number_format = money
            r += 1
        ws.cell(row=r, column=ncols - 1, value="மொத்தம்").font = bold
        t = ws.cell(row=r, column=ncols, value=data["total"]); t.font = bold; t.number_format = money
        for c in range(1, ncols + 1): ws.cell(row=r, column=c).border = box
        ws.cell(row=r + 2, column=1, value="In Words: " + data["inWords"])
        for c, w in enumerate(spec["widths"], 1): ws.column_dimensions[get_column_letter(c)].width = w
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        fname = "%s_%s.xlsx" % (spec["file"], data["month"].replace("/", "-"))
    else:
        cols = data["cols"]
        n = len(cols) + 4                       # வ.எண். + பெயர் + தலைப்புகள் + மொத்த செலவினம் (நாளிதழ்/வாடகை தவிர்த்து) + மொத்தம்
        if kind == "paycenter":
            ws.title = "ஊதிய மையச் செலவினம்"
            title("திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு", n, 1, 14)
            title("ஊதிய மையங்கள் வாரியாகச் செலவினம்", n, 2, 12)
            title("மாதம்: " + data["month"], n, 3, 12)
            first = "ஊதிய மையம் பெயர்"
            fname = "PayCentre_Expense_%s.xlsx" % data["month"].replace("/", "-")
        else:
            ws.title = "ஆண்டுச் சுருக்கம்"
            title("திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு", n, 1, 14)
            title("ஆண்டுச் சுருக்கம் — மாதாந்திரச் செலவினம்", n, 2, 12)
            title("நிதியாண்டு: " + data["fy"], n, 3, 12)
            first = "மாதம்"
            fname = "Yearly_Summary_%s.xlsx" % data["fy"]
        for c, h in enumerate(["வ.எண்.", first] + [x["title"] for x in cols] + ["மொத்த செலவினம் (நாளிதழ் / வாடகை தவிர்த்து)", "மொத்தம்"], 1):
            x = ws.cell(row=5, column=c, value=h); x.font = bold; x.fill = head_fill; x.alignment = center; x.border = box
        ws.row_dimensions[5].height = 75
        r = 6
        for i, row in enumerate(data["rows"], 1):
            vals = [i, row["label"]] + row["vals"] + [row["net"], row["total"]]
            for c, v in enumerate(vals, 1):
                x = ws.cell(row=r, column=c, value=v); x.border = box
                if c > 2: x.number_format = money
                if c == 1: x.alignment = Alignment(horizontal="center")
            r += 1
        tot = data["totals"]
        vals = ["", tot["label"]] + tot["vals"] + [tot["net"], tot["total"]]
        for c, v in enumerate(vals, 1):
            x = ws.cell(row=r, column=c, value=v); x.font = bold; x.border = box; x.fill = head_fill
            if c > 2: x.number_format = money
        ws.column_dimensions["A"].width = 8
        ws.column_dimensions["B"].width = 30
        for c in range(3, n + 1): ws.column_dimensions[get_column_letter(c)].width = 15
        ws.freeze_panes = "C6"
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True

    buf = io.BytesIO()
    wb.save(buf)
    from urllib.parse import quote
    safe = quote(fname.replace("/", "-"))
    return Response(buf.getvalue(),
                    mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=\"report.xlsx\"; filename*=UTF-8''" + safe})


# ------------------------------------------------------------------
#  பக்கங்கள் + Admin உள்நுழைவு
# ------------------------------------------------------------------
DEFAULT_ADMIN_PASSWORD = "Dlodgl@789"   # Render-ல் ADMIN_PASSWORD அமைத்தால் அதுவே முன்னுரிமை
NEXT_OK = {"/", "/admin", "/admin/import"}

with open(os.path.join(BASE, "templates", "login.html"), encoding="utf-8") as _f:
    LANDING = _f.read()


def landing_page(error="", next_url="/", open_admin=False):
    err = f'<p class="err">{escape(error)}</p>' if error else ""
    try:
        from receipts_module import window_info
        rwin = window_info()["scroll"]
    except Exception:
        rwin = "வரவினப் பதிவுக் காலத்தை நிர்வாகி அறிவிப்பார்."
    html = (LANDING.replace("__ERR__", err).replace("__NEXT__", escape(next_url))
            .replace("__RWIN__", str(escape(rwin)))
            .replace("__OPEN__", "true" if open_admin else "false"))
    return Response(date_settings.fill(html), mimetype="text/html")


@rpc
def getDateSettings():
    return {"success": True, "values": date_settings.get()}


@rpc
def saveDateSettings(values):
    err = date_settings.save(values or {}, str(session.get("admin_user") or "Admin"))
    return {"success": not err, "message": err or "தேதிகள் சேமிக்கப்பட்டன."}


ADMIN_ONLY.update({"getDateSettings", "saveDateSettings"})


@app.get("/")
def index():
    if not (session.get("admin") or session.get("librarian")):
        return landing_page(open_admin="admin" in request.args)
    is_admin = bool(session.get("admin"))
    if is_admin and "librarian" not in request.args:
        return redirect("/admin")
    page = date_settings.fill(INDEX_HTML.replace(ADMIN_PLACEHOLDER, "true" if is_admin else "false"))
    return Response(page, mimetype="text/html")


@app.post("/login")
def login():
    role = request.form.get("role", "")
    nxt = request.form.get("next", "/")
    if nxt not in NEXT_OK:
        nxt = "/"
    session.clear()
    if role == "librarian":
        session.permanent = True
        session["librarian"] = True
        return redirect("/")            # நூலகருக்கு Admin பக்கம் இல்லை
    if role == "admin":
        expected = os.environ.get("ADMIN_PASSWORD") or DEFAULT_ADMIN_PASSWORD
        given = request.form.get("password", "")
        if hmac.compare_digest(given.encode(), expected.encode()):
            session.permanent = True
            session["admin"] = True
            return redirect("/admin" if nxt in ("/", "/admin/import") else nxt)
        time.sleep(1)                   # தொடர்ந்து யூகிப்பதைத் தடுக்க
        return landing_page("கடவுச்சொல் தவறு", nxt, open_admin=True)
    return redirect("/")


TEST_LOGIN_HTML = """<!doctype html><html lang="ta"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>சோதனை நூலக உள்நுழைவு</title><body style="font-family:Arial,'Noto Sans Tamil',sans-serif;background:#f4f6fa;display:flex;justify-content:center;padding:30px 12px">
<form method="post" style="background:#fff;border-radius:10px;padding:24px;max-width:380px;width:100%;box-shadow:0 2px 10px rgba(0,0,0,.12)">
<h2 style="margin-top:0;color:#0b3a6e">🧪 சோதனை நூலகம்</h2>
<p style="color:#475569;font-size:14px">நூலகரைப் போலவே (அனைத்து விதிகளுடன்) சோதிக்க. இங்கு உள்ளிடும் பதிவுகள் எந்த அறிக்கையிலும் சேராது. Admin கடவுச்சொல் தேவை.</p>
__ERR__
<input type="password" name="password" placeholder="Admin கடவுச்சொல்" required style="width:100%;box-sizing:border-box;padding:10px;font-size:16px;margin:8px 0 14px">
<button style="width:100%;padding:12px;border:0;border-radius:6px;background:#1b7a4b;color:#fff;font-size:16px;font-weight:700">சோதனை நூலகராக உள்நுழை</button>
</form></body></html>"""


@app.route("/test-login", methods=["GET", "POST"])
def test_login():
    """சோதனை நூலகத்தைக் காட்டும் நூலகர் உள்நுழைவு (Admin கடவுச்சொல்); Admin விதிவிலக்குகள் பொருந்தாது."""
    if request.method == "GET":
        return Response(TEST_LOGIN_HTML.replace("__ERR__", ""), mimetype="text/html")
    expected = os.environ.get("ADMIN_PASSWORD") or DEFAULT_ADMIN_PASSWORD
    if hmac.compare_digest(request.form.get("password", "").encode(), expected.encode()):
        session.clear()
        session.permanent = True
        session["librarian"] = True
        session["tester"] = True
        return redirect("/")
    time.sleep(1)
    return Response(TEST_LOGIN_HTML.replace("__ERR__", '<p style="color:#b91c1c;font-weight:700">கடவுச்சொல் தவறு</p>'), mimetype="text/html")


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/")


# ------------------------------------------------------------------
#  Admin — CSV தரவு இறக்கம் (upload)
# ------------------------------------------------------------------
IMPORT_ORDER = ["libraries", "newspapers", "map", "holidays", "leave", "rent", "dailywage", "claims"]

with open(os.path.join(BASE, "templates", "admin.html"), encoding="utf-8") as _f:
    ADMIN_HTML = _f.read()

# Excel கோப்புகள்: வகை -> (கோப்புப் பெயர், தலைப்பு வரிகள், மாதிரி வரி, நெடுவரிசை அகலங்கள்)
# ஏற்கனவே பதிவு உள்ளவற்றை நிரப்பித் தரும்; பதிவு இல்லையெனில் மட்டும் மாதிரி வரி வரும்.
def _hist_template():
    """ஏற்கனவே அனுமதித்த மாதங்கள் — புதிய (தொகை மட்டும்) மாதிரி Excel. மொத்த நெடுவரிசைகள் சூத்திரமாக இருக்கும்."""
    heads = [t for t, _ in importer.HIST_NEW_COLS]
    sample = [""] * len(heads)
    sample[0], sample[1], sample[2] = "04/2024", "எடுத்துக்காட்டு ஊதிய மையம்", "எடுத்துக்காட்டு நூலகம்"
    widths = [12, 26, 34, 14] + [16] * (len(heads) - 4)
    return ("approved_months_template.xlsx", [heads], sample, widths)


HIST_FORMULA_ROWS = 1500      # சூத்திரம் முன்பே நிரப்பப்படும் வரிகள்


def _receipts_template():
    """ஏற்கனவே பதிவான வரவினங்கள் — மாதிரி Excel (மொத்தம் சூத்திரம்; நூல் இருப்பு இல்லை)."""
    heads = [t for t, _ in importer.RECEIPT_COLS]
    sample = [""] * len(heads)
    sample[0], sample[1], sample[2], sample[3] = "04/2024", "எடுத்துக்காட்டு நூலகம்", "627901018885", "05/04/2024"
    sample[4], sample[5] = 500, 1200
    sample[15], sample[16], sample[17] = 850, 420, 380
    widths = [12, 34, 26, 16] + [14] * 10 + [14, 16, 16, 18]
    return ("receipts_approved_template.xlsx", [heads], sample, widths)


def _add_receipt_formulas(ws, last_row=HIST_FORMULA_ROWS):
    """'மொத்தம்' = காப்புத்தொகை முதல் இதர வரவுகள் வரை கூட்டுத்தொகை. மாதம் / UPI / தேதி உரையாக இருக்கும்."""
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    ix = {k: i + 1 for i, (_, k) in enumerate(importer.RECEIPT_COLS)}
    L = lambda k: get_column_letter(ix[k])
    fill = PatternFill("solid", fgColor="EEF2FA")
    for r in range(2, last_row + 1):
        f = (f"=IF(${L('_lib')}{r}=\"\",\"\",SUM({L('security')}{r}:{L('other_income')}{r}))")
        c = ws.cell(r, ix["_total"], f)
        c.fill = fill
        c.font = Font(name="Nirmala UI", bold=True)
        for k in ("_month", "_upi", "_date"):
            ws.cell(r, ix[k]).number_format = "@"




def _add_hist_formulas(ws, last_row=HIST_FORMULA_ROWS):
    """U = மொத்தம் (பேருந்து..பிற 2), Z = நாளிதழ்/வாடகை தவிர்த்த மொத்தம், AA = மொத்த செலவினம்."""
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    ix = {k: i + 1 for i, (_, k) in enumerate(importer.HIST_NEW_COLS)}
    L = lambda k: get_column_letter(ix[k])
    fill = PatternFill("solid", fgColor="EEF2FA")
    for r in range(2, last_row + 1):
        lib = f"${L('_lib')}{r}"
        sub = (f"=IF({lib}=\"\",\"\",SUM({L('busAmount')}{r}:{L('photocopyAmount')}{r},"
               f"{L('otherExpense1Amount')}{r},{L('otherExpense2Amount')}{r}))")
        total = (f"=IF({lib}=\"\",\"\",SUM({L('_papers')}{r}:{L('dailyGuardAmount')}{r},"
                 f"{L('partTimeAmount')}{r},{L('_sub')}{r}:{L('toiletCleaningAmount')}{r}))")
        ex = f"=IF({lib}=\"\",\"\",{L('_total')}{r}-{L('_papers')}{r}-{L('rentAmount')}{r})"
        for key, f in (("_sub", sub), ("_total", total), ("_total_ex", ex)):
            c = ws.cell(r, ix[key], f)
            c.fill = fill
            c.font = Font(name="Nirmala UI", bold=True)
        ws.cell(r, 1).number_format = "@"          # 04/2024 தேதியாக மாறாமல் இருக்க


def _stats_base_template():
    """மார்ச் 2024 நூலகப் புள்ளி விவரம் — நூலகங்கள் வகை வாரியாக நிரப்பப்பட்டு; எண்கள் மட்டும் நிரப்ப வேண்டும்."""
    heads = [t for t, _ in importer.STATS_BASE_COLS]
    sample = [1, "கிளை நூலகம்", "எடுத்துக்காட்டு நூலகம்", 15, 1200, 10, 2, 1]
    return ("stats_base_march2024_template.xlsx", [heads], sample, [8, 26, 38, 18, 16, 14, 16, 16])


TEMPLATE_XLSX = {
    "claims_approved": _hist_template(),
    "stats_base": _stats_base_template(),
    "receipts_approved": _receipts_template(),
    "libraries": ("libraries_template.xlsx",
                  [["நூலகத்தின் பெயர்", "நூலக குறியீடு", "மின்னஞ்சல்", "நூலக வகை", "ஊதிய மையம்"]],
                  ["எடுத்துக்காட்டு நூலகம்", "TNDPL00001", "library@example.com", "கிளை நூலகம்", "எடுத்துக்காட்டு ஊதிய மையம்"],
                  [38, 18, 32, 24, 30]),
    "holidays": ("holidays_template.xlsx",
                 [["விடுமுறை தேதி (dd/mm/yyyy)", "விடுமுறை பெயர்"]],
                 ["26/01/2026", "குடியரசு தினம்"],
                 [28, 34]),
    "leave": ("leave_template.xlsx",
              [["நூலகர் விடுப்பு விவரம்", ""], ["நூலகத்தின் பெயர்", "விடுப்பு நாட்கள்"]],
              ["எடுத்துக்காட்டு நூலகம்", 0],
              [38, 18]),
    "staff": ("staff_template.xlsx",
              [["வ.எண்.", "நூலகத்தின் பெயர்", "பணியாளர் பெயர் (தினக்கூலி எனில் நூலகப் பெயரையே இடவும்)", "பணியாளர் எண்"]],
              [1, "எடுத்துக்காட்டு நூலகம்", "எடுத்துக்காட்டு பணியாளர்", "12345678901"],
              [8, 38, 44, 22]),
    "religious": ("religious_holidays_template.xlsx",
                  [["வரையறுக்கப்பட்ட விடுப்பு தேதி (dd/mm/yyyy)", "விடுப்பு பெயர்"]],
                  ["12/11/2026", "எடுத்துக்காட்டு பண்டிகை"],
                  [30, 34]),
    "dailywage": ("dailywage_template.xlsx",
                  [["தினக்கூலி பணியாளர் அனுமதிக்கப்பட்ட நூலகங்கள்", "பணியாளர் எண்ணிக்கை"]],
                  ["எடுத்துக்காட்டு நூலகம்", 1],
                  [44, 22]),
    "vendors_paper": ("vendors_paper_template.xlsx",
                      [["LIBRARY CODE", "LIBRARY NAME", "VENDOR CODE", "NAME", "PAN NUMBER", "BANK NAME", "BRANCH", "IFSC CODE", "ACCOUNT NUMBER"]],
                      ["TNDPL00001", "எடுத்துக்காட்டு நூலகம்", "V001", "எடுத்துக்காட்டு Vendor", "ABCDE1234F", "State Bank of India", "Dindigul", "SBIN0000001", "123456789012"],
                      [18, 34, 16, 34, 16, 26, 22, 16, 24]),
    "vendors_rent": ("vendors_rent_template.xlsx",
                     [["LIBRARY CODE", "LIBRARY NAME", "VENDOR CODE", "NAME", "PAN NUMBER", "BANK NAME", "BRANCH", "IFSC CODE", "ACCOUNT NUMBER"]],
                     ["TNDPL00001", "எடுத்துக்காட்டு நூலகம்", "R001", "எடுத்துக்காட்டு உரிமையாளர்", "", "State Bank of India", "Dindigul", "SBIN0000001", "123456789012"],
                     [18, 34, 16, 34, 16, 26, 22, 16, 24]),
}


def _template_rows(kind):
    """தரவுத்தளத்தில் உள்ள பதிவுகளை Excel வரிகளாகத் தரும் (இல்லையெனில் [])."""
    try:
        if kind == "stats_base":
            from receipts_module import _group_of, LIB_GROUPS
            libs = db.fetch_all("SELECT l.id, l.name, l.lib_type, b.fee, b.members, b.patrons, b.chief_patrons, b.donors "
                                "FROM libraries l LEFT JOIN library_stats_base b ON b.library_name = l.name WHERE NOT l.is_test ORDER BY l.id")
            order = [t for _, t in LIB_GROUPS] + ["பிற நூலகங்கள்"]
            libs.sort(key=lambda r: (order.index(_group_of(r["lib_type"])), r["id"]))
            out = []
            for n, r in enumerate(libs, 1):
                z = lambda v: "" if v is None else (int(v) if float(v) == int(v) else float(v))
                out.append([n, r["lib_type"] or "", r["name"], z(r["fee"]), z(r["members"]), z(r["patrons"]),
                            z(r["chief_patrons"]), z(r["donors"])])
            return out
        if kind == "libraries":
            return [[r["name"], r["code"] or "", r["emails"], r["lib_type"], r["pay_center"]] for r in
                    db.fetch_all("SELECT name, code, emails, lib_type, pay_center FROM libraries WHERE NOT is_test ORDER BY id")]
        if kind == "holidays":
            return [[r["holiday_date"].strftime("%d/%m/%Y"), r["name"]] for r in
                    db.fetch_all("SELECT holiday_date, name FROM holidays ORDER BY holiday_date")]
        if kind == "leave":
            return [[r["name"], jnum(r["leave_days"])] for r in
                    db.fetch_all("SELECT l.name, s.leave_days FROM staff_leave_days s "
                                 "JOIN libraries l ON l.id = s.library_id WHERE NOT l.is_test ORDER BY l.id")]
        if kind == "staff":
            out = []
            for n, r in enumerate(db.fetch_all(
                    "SELECT l.name AS lib, s.staff_name, s.staff_no, s.is_daily_wage FROM library_staff s "
                    "JOIN libraries l ON l.id = s.library_id WHERE (NOT l.is_test OR l.is_office) ORDER BY l.is_office, l.id, s.is_daily_wage, s.id"), 1):
                out.append([n, r["lib"], r["lib"] if r["is_daily_wage"] else r["staff_name"], r["staff_no"]])
            return out
        if kind == "religious":
            return [[r["holiday_date"].strftime("%d/%m/%Y"), r["name"]] for r in
                    db.fetch_all("SELECT holiday_date, name FROM religious_holidays ORDER BY holiday_date")]
        if kind == "dailywage":
            return [[r["name"], int(r["workers"])] for r in
                    db.fetch_all("SELECT l.name, d.workers FROM daily_wage_permission d "
                                 "JOIN libraries l ON l.id = d.library_id WHERE NOT l.is_test ORDER BY l.id")]
        if kind in ("vendors_paper", "vendors_rent"):
            k = "paper" if kind == "vendors_paper" else "rent"
            out = []
            for r in db.fetch_all("SELECT l.code AS lib_code, l.name AS lib_name, v.* FROM vendors v JOIN libraries l ON l.id = v.library_id "
                                  "WHERE v.kind = %s AND NOT l.is_test ORDER BY l.id, v.id", (k,)):
                row = [r["lib_code"] or "", r["lib_name"] or "", r["vendor_code"], r["name"], r["pan_no"], r["bank_name"], r["branch"], r["ifsc"], r["account_no"]]
                out.append(row)
            return out
    except Exception:
        app.logger.exception("template data %s", kind)
    return []


def build_template(kind):
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    fname, heads, sample, widths = TEMPLATE_XLSX[kind]
    data = _template_rows(kind)
    wb = Workbook()
    ws = wb.active
    ws.title = "தரவு"
    for h in heads:
        ws.append(h)
    if data:
        for row in data:
            ws.append(row)
    else:
        ws.append(sample)               # பதிவு இல்லையெனில் மட்டும் மாதிரி வரி
    for r in range(1, len(heads) + 1):
        for c in ws[r]:
            c.font = Font(name="Nirmala UI", bold=True, color="FFFFFF", size=12)
            c.fill = PatternFill("solid", fgColor="12306B")
            c.alignment = Alignment(vertical="center", wrap_text=True)
    if not data:
        for c in ws[len(heads) + 1]:
            c.font = Font(name="Nirmala UI", italic=True, color="808080")
    for i, w in enumerate(widths):
        ws.column_dimensions[get_column_letter(i + 1)].width = w
    ws.freeze_panes = ws.cell(len(heads) + 1, 1)
    # குறியீடு உரையாக இருக்க (முன் பூஜ்யம் போகாமல்); தேதி உரையாகவே இருக்கும்
    if kind == "claims_approved":
        _add_hist_formulas(ws)
    if kind == "receipts_approved":
        _add_receipt_formulas(ws)
    if kind == "libraries":
        for r in range(len(heads) + 1, max(ws.max_row, 400) + 1):
            ws.cell(r, 2).number_format = "@"
    if kind == "staff":                 # பணியாளர் எண் உரையாகவே இருக்க
        for r in range(len(heads) + 1, max(ws.max_row, 600) + 1):
            ws.cell(r, 4).number_format = "@"
    if kind in ("vendors_paper", "vendors_rent"):      # குறியீடு / PAN / IFSC / கணக்கு எண் உரையாகவே இருக்க (முன் பூஜ்யம் போகாமல்)
        for r in range(len(heads) + 1, max(ws.max_row, 400) + 1):
            for c in range(1, 9):
                ws.cell(r, c).number_format = "@"
    buf = io.BytesIO()
    wb.save(buf)
    return fname, buf.getvalue()


@app.get("/admin")
def admin_home():
    if not session.get("admin"):
        return landing_page(next_url="/admin", open_admin=True)
    return Response(ADMIN_HTML, mimetype="text/html")


@app.get("/admin/library-reports")
def admin_library_reports_page():
    """Admin: நூலகம் தேர்ந்து நூலகர் ஆண்டு அறிக்கைகளைப் பார்த்தல் / PDF."""
    if not session.get("admin"):
        return landing_page(next_url="/admin/library-reports", open_admin=True)
    return render_template("admin_library_reports.html")


# ------------------------------------------------------------------
#  8. பட்டுவாடா பதிவேடு
# ------------------------------------------------------------------
def _office_date(name, my):
    """ரொக்கப் பதிவேட்டில் உள்ள 'அலுவலகத் தொகை கிடைத்த தேதி' (இல்லையெனில் காலி)."""
    r = db.fetch_one("SELECT data FROM cash_entries WHERE library_name = %s AND month_year = %s", (name, my))
    return ((r or {}).get("data") or {}).get("office", "")


def _set_office_date(name, my, value):
    """ரொக்கப் பதிவேட்டில் தேதி இல்லாதபோது மட்டும் சேர்க்கும்."""
    try:
        d = dt.date.fromisoformat(str(value)).isoformat()
    except ValueError:
        return
    if not _office_date(name, my):
        db.execute("INSERT INTO cash_entries (library_name, month_year, data) VALUES (%s, %s, %s) "
                   "ON CONFLICT (library_name, month_year) DO UPDATE SET data = cash_entries.data || EXCLUDED.data",
                   (name, my, json.dumps({"office": d})))


# ---- 9. ஊதிய மைய பட்டுவாடா பதிவேடு (7 ஊதிய மைய நூலகங்கள் மட்டும்) ----
_PAY_HEAD_RE = re.compile(r"^கி\s*0*(1|5|19|33|37|43|56)\s*\.")


@rpc
def getPayCenterRegister(libraryName, monthYear):
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()
    if not (session.get("admin") or session.get("librarian")):
        return {"success": False, "message": "உள்நுழைவு தேவை."}
    head = db.fetch_one("SELECT btrim(pay_center) AS pc FROM libraries WHERE name = %s", (name,))
    if not _PAY_HEAD_RE.match(name) or not head or not head["pc"]:
        return {"success": False, "message": "இப்பதிவேடு ஊதிய மைய நூலகங்களுக்கு மட்டும்."}
    if not re.fullmatch(r"(0[1-9]|1[0-2])/\d{4}", my):
        return {"success": False, "message": "மாதத்தைத் தேர்ந்தெடுக்கவும்."}
    early = _before_start(my)
    if early:
        return early
    saved = db.fetch_one("SELECT dates FROM disbursement_register WHERE library_name = %s AND month_year = %s",
                         ("PC:" + name, my)) or {}
    rows, missing = [], 0
    for lib in db.fetch_all("SELECT name FROM libraries WHERE btrim(pay_center) = %s AND NOT COALESCE(is_test, FALSE) "
                            "ORDER BY id", (head["pc"],)):
        v, err = _voucher_data(lib["name"], my)
        if err or not v["approved"]:
            missing += 1
            continue
        amt = sum(i["amt"] for i in v["items"]
                  if not (i["head"] == "நாளிதழ்கள்" or i["head"].startswith("கட்டட வாடகை")))
        if amt > 0:
            rows.append({"library": lib["name"], "amt": round(amt, 2),
                         "date": (saved.get("dates") or {}).get(lib["name"], "")})
    office = _office_date(name, my)
    return {"success": True, "library": name, "payCenter": head["pc"], "month": my, "rows": rows,
            "missing": missing, "recd": office, "locked": bool(office)}


@rpc
def savePayCenterRegister(libraryName, monthYear, recd, dates):
    cur = getPayCenterRegister(libraryName, monthYear)
    if not cur["success"]:
        return cur
    clean = {}
    for k, val in (dates or {}).items():
        try:
            clean[str(k)] = dt.date.fromisoformat(str(val)).isoformat()
        except ValueError:
            pass
    db.execute("INSERT INTO disbursement_register (library_name, month_year, dates) VALUES (%s, %s, %s) "
               "ON CONFLICT (library_name, month_year) DO UPDATE SET dates = EXCLUDED.dates",
               ("PC:" + cur["library"], cur["month"], json.dumps(clean, ensure_ascii=False)))
    _set_office_date(cur["library"], cur["month"], recd)
    return {"success": True, "message": "சேமிக்கப்பட்டது."}


@app.get("/pc-disbursement")
def pc_disbursement_page():
    if not (session.get("admin") or session.get("librarian")):
        return landing_page(next_url="/")
    return render_template("pc_disbursement.html", is_admin=bool(session.get("admin")))


@rpc
def getDisbursementRegister(libraryName, monthYear):
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()
    early = _before_start(my)
    if early:
        return early
    v, err = _voucher_data(name, my)
    if err:
        return err
    if not v["approved"]:
        return {"success": False, "message": "இந்த மாதச் செலவினம் இன்னும் அனுமதிக்கப்படவில்லை."}
    saved = db.fetch_one("SELECT librarian_name, dates FROM disbursement_register "
                         "WHERE library_name = %s AND month_year = %s", (name, my)) or {}
    bank = db.fetch_one("SELECT to_char(credit_date, 'YYYY-MM-DD') AS d FROM bank_credit_dates WHERE month_year = %s", (my,))
    rows = []
    for it in v["items"]:
        h = it["head"]
        direct = h == "நாளிதழ்கள்" or h.startswith("கட்டட வாடகை")
        wage = "தினக்கூலி" in h and "காவலர்" not in h
        rows.append({"head": h, "amt": it["amt"], "direct": direct, "wage": wage, "person": it["person"],
                     "date": (bank or {}).get("d", "") if direct else (saved.get("dates") or {}).get(h, "")})
    office = _office_date(name, my)
    recd = office or (saved.get("dates") or {}).get("__recd", "")
    return {"success": True, "library": name, "month": my, "rows": rows, "recd": recd, "locked": bool(office),
            "librarian": saved.get("librarian_name", ""), "bankDate": (bank or {}).get("d", "")}


@rpc
def saveDisbursementRegister(libraryName, monthYear, librarian, dates):
    name, my, who = (str(x or "").strip() for x in (libraryName, monthYear, librarian))
    if not name or not my:
        return {"success": False, "message": "நூலகம், மாதம் தேவை."}
    clean = {}
    for k, val in (dates or {}).items():
        try:
            clean[str(k)] = dt.date.fromisoformat(str(val)).isoformat()
        except ValueError:
            pass
    db.execute("INSERT INTO disbursement_register (library_name, month_year, librarian_name, dates) "
               "VALUES (%s, %s, %s, %s) ON CONFLICT (library_name, month_year) DO UPDATE "
               "SET librarian_name = EXCLUDED.librarian_name, dates = EXCLUDED.dates",
               (name, my, who, json.dumps(clean, ensure_ascii=False)))
    _set_office_date(name, my, clean.get("__recd", ""))
    return {"success": True, "message": "சேமிக்கப்பட்டது."}


@rpc
def saveBankCreditDate(monthYear, date):
    my = str(monthYear or "").strip()
    try:
        d = dt.date.fromisoformat(str(date))
    except ValueError:
        return {"success": False, "message": "தேதியைத் தேர்ந்தெடுக்கவும்."}
    db.execute("INSERT INTO bank_credit_dates (month_year, credit_date) VALUES (%s, %s) "
               "ON CONFLICT (month_year) DO UPDATE SET credit_date = EXCLUDED.credit_date", (my, d))
    return {"success": True, "message": my + " – அனைத்து நூலகங்களுக்கும் சேமிக்கப்பட்டது."}


ADMIN_ONLY.add("saveBankCreditDate")


@app.get("/disbursement")
def disbursement_page():
    if not (session.get("admin") or session.get("librarian")):
        return landing_page(next_url="/")
    return render_template("disbursement.html", is_admin=bool(session.get("admin")))


# ------------------------------------------------------------------
#  7. மாதிரி ரொக்கப் பதிவேடு (ஏப்ரல் 2024 முதல்)
# ------------------------------------------------------------------
def _cash_start():
    """Admin நிர்ணயித்த ஆரம்பக் காலம் (ஆண்டு, மாதம்). நிர்ணயிக்காவிடில் ஏப்ரல் 2026."""
    r = db.fetch_one("SELECT start_month FROM cash_settings WHERE id = 1")
    k = r["start_month"] if r else "04/2026"
    return int(k[3:]), int(k[:2])


def _before_start(my):
    y, m = _cash_start()
    try:
        early = (int(my[3:]), int(my[:2])) < (y, m)
    except ValueError:
        return None
    return {"success": False, "message": "பதிவேடு %02d/%d முதல் மட்டுமே." % (m, y)} if early else None


@rpc
def getCashStart():
    y, m = _cash_start()
    return {"success": True, "year": y, "month": m}


@rpc
def saveCashStart(year, month):
    try:
        d = dt.date(int(year), int(month), 1)
    except (ValueError, TypeError):
        return {"success": False, "message": "மாதம், ஆண்டைத் தேர்ந்தெடுக்கவும்."}
    db.execute("INSERT INTO cash_settings (id, start_month) VALUES (1, %s) "
               "ON CONFLICT (id) DO UPDATE SET start_month = EXCLUDED.start_month", (d.strftime("%m/%Y"),))
    return {"success": True, "message": "ஆரம்பக் காலம் சேமிக்கப்பட்டது."}


ADMIN_ONLY.add("saveCashStart")


def _cash_receipts(name, months):
    out = {}
    for r in db.fetch_all("SELECT * FROM library_receipts WHERE library_name = %s AND status = 'approved' "
                          "AND mode = 'income' AND month_year = ANY(%s)", (name, list(months))):
        out[r["month_year"]] = [{"head": t, "amt": float(r[c]), "bank": str(r["payment_dates"] or r["payment_date"] or "")}
                                for t, c in RECEIPT_YEAR_COLS if (r[c] or 0) > 0]
    return out


def _cash_deposits(name, my, receipts):
    """வங்கியில் செலுத்தியவை [{date, amt}]. பாஸ்புத்தக UPI மொத்தம் பொருந்தினால் UPI தேதி வாரியாக; இல்லையெனில் இனம் வாரியாக."""
    tx = db.fetch_all("SELECT to_char(t.transaction_date, 'YYYY-MM-DD') AS d, SUM(t.amount) AS a "
                      "FROM receipt_bank_transactions t JOIN library_receipts r ON r.id = t.receipt_id "
                      "WHERE r.library_name = %s AND r.month_year = %s AND r.status = 'approved' AND r.mode = 'income' "
                      "GROUP BY t.transaction_date ORDER BY t.transaction_date", (name, my))
    if tx and round(sum(float(x["a"]) for x in tx), 2) == round(sum(x["amt"] for x in receipts), 2):
        return [{"date": x["d"], "amt": float(x["a"]), "head": ""} for x in tx]
    # Excel மூலம் ஏற்றிய பழைய பதிவுகள்: பல தேதிகள் இருந்தால் கடைசித் தேதி
    return [{"date": max(x.strip()[:10] for x in r["bank"].split(",")), "amt": r["amt"], "head": r["head"]} for r in receipts]


@rpc
def getCashMonth(libraryName, monthYear):
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()
    try:
        m, y = int(my[:2]), int(my[3:])
        dt.date(y, m, 1)
    except ValueError:
        return {"success": False, "message": "மாதத்தைத் தேர்ந்தெடுக்கவும்."}
    if not name:
        return {"success": False, "message": "நூலகத்தைத் தேர்ந்தெடுக்கவும்."}
    early = _before_start(my)
    if early:
        return early
    op = db.fetch_one("SELECT amount FROM cash_opening WHERE library_name = %s", (name,))
    saved = {r["month_year"]: r["data"] for r in db.fetch_all(
        "SELECT month_year, data FROM cash_entries WHERE library_name = %s", (name,))}
    months, (yy, mm) = [], _cash_start()
    while (yy, mm) <= (y, m):
        months.append("%02d/%d" % (mm, yy))
        yy, mm = (yy + 1, 1) if mm == 12 else (yy, mm + 1)
    rec = _cash_receipts(name, months)
    rows = db.fetch_all("SELECT id, month_year, to_char(rdate, 'YYYY-MM-DD') AS date, first_no, last_no, heads, series, receipt_id "
                        "FROM cash_receipts WHERE library_name = %s AND (receipt_id IS NULL OR receipt_id IN "
                        "(SELECT id FROM library_receipts WHERE status = 'approved')) ORDER BY series, first_no", (name,))
    key = lambda k: (int(k[3:]), int(k[:2]))
    rows = [x for x in rows if key(x["month_year"]) >= _cash_start()]
    bal = float(op["amount"]) if op else 0.0
    left, prev_left = {}, {}
    for k in months:
        if k == my:
            prev_left = dict(left)
        for r in rec.get(k, []):
            left[r["head"]] = left.get(r["head"], 0) + r["amt"]
            if k != my:
                bal -= r["amt"]
    for x in rows:
        if key(x["month_year"]) <= (y, m):
            for h, a in x["heads"].items():
                left[h] = left.get(h, 0) - a
                if x["month_year"] != my:
                    prev_left[h] = prev_left.get(h, 0) - a
                    bal += a
    all_nos = db.fetch_all("SELECT series, first_no, last_no, to_char(rdate, 'YYYY-MM-DD') AS date FROM cash_receipts "
                           "WHERE library_name = %s", (name,))
    general = [x for x in all_nos if x["series"] == "G"]
    stat = db.fetch_one("SELECT fee FROM library_stats_base WHERE library_name = %s", (name,))
    v, _ = _voucher_data(name, my)
    bank = db.fetch_one("SELECT to_char(credit_date, 'YYYY-MM-DD') AS d FROM bank_credit_dates WHERE month_year = %s", (my,))
    dis = db.fetch_one("SELECT dates FROM disbursement_register WHERE library_name = %s AND month_year = %s", (name, my))
    waiting = db.fetch_one("SELECT total_amount FROM library_receipts WHERE library_name = %s AND month_year = %s "
                           "AND status = 'pending' AND mode = 'income'", (name, my))
    return {"success": True, "deposits": _cash_deposits(name, my, rec.get(my, [])),
            "pendingApproval": float(waiting["total_amount"]) if waiting else 0,
            "prevLeft": {h: round(a, 2) for h, a in prev_left.items() if round(a, 2)},
            "library": name, "month": my, "startTxt": "%02d/%d" % _cash_start()[::-1], "openingSet": bool(op), "opening": round(bal, 2),
            "receipts": rec.get(my, []), "entry": saved.get(my, {}),
            "heads": [t for t, _ in RECEIPT_YEAR_COLS],
            "vouchers": [x for x in rows if x["month_year"] == my],
            "left": {h: round(a, 2) for h, a in left.items() if round(a, 2)},
            "earlierPending": any(round(a, 2) > 0 for a in prev_left.values()),
            "later": any(key(x["month_year"]) > (y, m) for x in rows),
            "nextNo": receipt_numbers.next_no(general, "G"),
            "lastDate": max((x["date"] for x in general), default=""),
            "fee": float((stat or {}).get("fee") or 0), "rate": 10 if "மாவட்ட மைய" in name else 5,
            "items": [{"head": i["head"], "amt": i["amt"]} for i in v["items"]] if v and v["approved"] else [],
            "bankDate": (bank or {}).get("d", ""), "dates": (dis or {}).get("dates", {})}


@rpc
def saveCashMonth(libraryName, monthYear, entry, opening=None):
    cur = getCashMonth(libraryName, monthYear)
    if not cur["success"]:
        return cur
    entry = entry if isinstance(entry, dict) else {}
    try:
        for k in ("extra", "sep"):
            entry[k] = [{"date": dt.date.fromisoformat(x["date"]).isoformat(), "head": str(x["head"]).strip(),
                         "receipt": str(x.get("receipt", "")).strip(), "amt": round(float(x["amt"]), 2)}
                        for x in entry.get(k, [])]
            if any(not x["head"] or not 0 < x["amt"] < 1e9 for x in entry[k]):
                raise ValueError
        if not cur["openingSet"]:
            ob = float(opening)
            if not 0 <= ob < 1e9:
                raise ValueError
            db.execute("INSERT INTO cash_opening (library_name, amount) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                       (cur["library"], ob))
    except (ValueError, TypeError, KeyError):
        return {"success": False, "message": "ஆரம்ப இருப்பு, தேதி, இனம், தொகை ஆகியவற்றைச் சரியாக நிரப்பவும்."}
    db.execute("INSERT INTO cash_entries (library_name, month_year, data) VALUES (%s, %s, %s) "
               "ON CONFLICT (library_name, month_year) DO UPDATE SET data = EXCLUDED.data",
               (cur["library"], cur["month"], json.dumps(entry, ensure_ascii=False)))
    return {"success": True, "message": "சேமிக்கப்பட்டது."}


@rpc
def resetCash(libraryName, what, monthYear=""):
    """நூலகர் / Admin: what='month' (அந்த மாதப் பதிவு) அல்லது 'opening' (ஆரம்ப இருப்பு) அழித்தல்."""
    if not (session.get("admin") or session.get("librarian")):
        return {"success": False, "message": "உள்நுழைவு தேவை."}
    name, my = str(libraryName or "").strip(), str(monthYear or "").strip()
    if what == "opening" and name:
        if not session.get("admin") and db.fetch_one(
                "SELECT 1 FROM cash_receipts WHERE library_name = %s AND month_year <> %s AND receipt_id IS NULL", (name, my)):
            return {"success": False, "message": "பிற மாதங்களில் ரசீதுகள் உள்ளதால் ஆரம்ப இருப்பை Admin மட்டுமே அழிக்க முடியும்."}
        db.execute("DELETE FROM cash_opening WHERE library_name = %s", (name,))
    elif what == "month" and name and my:
        cur = getCashMonth(name, my)
        if cur.get("later"):
            return {"success": False, "message": "பிந்தைய மாதங்களின் பதிவை முதலில் அழிக்கவும்."}
        db.execute("DELETE FROM cash_receipts WHERE library_name = %s AND month_year = %s AND receipt_id IS NULL", (name, my))
        db.execute("DELETE FROM cash_entries WHERE library_name = %s AND month_year = %s", (name, my))
    else:
        return {"success": False, "message": "நூலகம், மாதத்தைத் தேர்ந்தெடுக்கவும்."}
    return {"success": True, "message": "அழிக்கப்பட்டது."}


@rpc
def addCashReceipt(libraryName, monthYear, r):
    cur = getCashMonth(libraryName, monthYear)
    if not cur["success"]:
        return cur
    fail = lambda t: {"success": False, "message": t}
    if cur["later"]:
        return fail("பிந்தைய மாதத்தில் ரசீதுகள் உள்ளன. இந்த மாதத்தில் சேர்க்க முடியாது.")
    if cur["earlierPending"]:
        return fail("முந்தைய மாதங்களின் மீதத் தொகைக்கு முதலில் ரசீது பதிவு செய்யவும்.")
    try:
        date = dt.date.fromisoformat(r["date"]).isoformat()
        kind, one = r["kind"], bool(r.get("single"))
        if kind == "lines":                 # ஒரு ரசீது, ஒன்று அல்லது பல இனங்கள்
            allowed = [t for t, _ in RECEIPT_YEAR_COLS]
            heads, count = {}, 1
            for h, a in r["heads"].items():
                a = round(float(a), 2)
                if h not in allowed or not 0 < a < 1e7:
                    raise ValueError
                heads[h] = a
            if not heads:
                raise ValueError
        elif kind == "other":
            head, amt = str(r["head"]), round(float(r["amt"]), 2)
            if head not in [t for t, _ in RECEIPT_YEAR_COLS] or not 0 < amt < 1e7:
                raise ValueError
            heads, count = {head: amt}, 1
        else:
            n = int(r["count"])
            if not 0 < n <= 100 or kind not in ("new", "old"):
                raise ValueError
            heads = {"சந்தாத் தொகை": n * cur["rate"]}
            if kind == "new":
                if cur["fee"] <= 0:
                    return fail("இந்த நூலகத்தின் காப்புத் தொகைக் கட்டணம் பதிவில் இல்லை.")
                heads["காப்புத் தொகை"] = n * cur["fee"]
            count = 1 if one else n
        first = cur["nextNo"] or int(r["start"])
        if first <= 0:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        return fail("தேதி, எண்ணிக்கை / தொகை, முதல் ரசீது எண்ணைச் சரியாக நிரப்பவும்.")
    if date < cur["lastDate"]:
        return fail("முந்தைய ரசீதின் தேதிக்கு முன் தேதி இருக்கக் கூடாது.")
    end = first + count - 1
    book_end = ((first - 1) // 100 + 1) * 100
    if end > book_end:
        return fail("இந்தப் புத்தகத்தில் %d ரசீதுகள் மட்டுமே உள்ளன. அவற்றை முதலில் பதிவு செய்யவும்." % (book_end - first + 1))
    if db.fetch_one("SELECT 1 FROM cash_receipts WHERE series = 'G' AND library_name = %s AND first_no <= %s AND last_no >= %s",
                    (cur["library"], end, first)):
        return fail("இந்த ரசீது எண் ஏற்கனவே பதிவாகியுள்ளது.")
    db.execute("INSERT INTO cash_receipts (library_name, month_year, rdate, first_no, last_no, heads) "
               "VALUES (%s, %s, %s, %s, %s, %s)",
               (cur["library"], cur["month"], date, first, end, json.dumps(heads, ensure_ascii=False)))
    return {"success": True, "message": "ரசீது சேர்க்கப்பட்டது."}


@rpc
def deleteLastCashReceipt(libraryName):
    db.execute("DELETE FROM cash_receipts WHERE id = (SELECT max(id) FROM cash_receipts WHERE library_name = %s AND receipt_id IS NULL)",
               (str(libraryName or "").strip(),))
    return {"success": True, "message": "கடைசி ரசீது நீக்கப்பட்டது."}


@app.get("/cashbook")
def cashbook_page():
    if not (session.get("admin") or session.get("librarian")):
        return landing_page(next_url="/")
    return render_template("cashbook.html", is_admin=bool(session.get("admin")))


@app.get("/admin/import")
def admin_import_page():
    return redirect("/admin#libraries")


@app.get("/admin/api/summary")
def admin_summary():
    denied = admin_required_json()
    if denied:
        return denied
    try:
        types = db.fetch_all("SELECT COALESCE(NULLIF(btrim(lib_type), ''), '(வகை இல்லை)') AS t, COUNT(*) AS n "
                             "FROM libraries WHERE NOT is_test GROUP BY 1 ORDER BY MIN(id)")
        tot = db.fetch_one("SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE emails <> '') AS with_email, "
                           "COUNT(*) FILTER (WHERE code IS NOT NULL) AS with_code FROM libraries WHERE NOT is_test")
        papers = db.fetch_one("SELECT COUNT(*) FILTER (WHERE name <> '') AS n FROM newspapers")
        return jsonify({"success": True, "libraries": tot["n"], "withEmail": tot["with_email"],
                        "withCode": tot["with_code"], "newspapers": papers["n"] if papers else 0,
                        "types": [{"type": r["t"], "count": r["n"]} for r in types]})
    except Exception as e:
        app.logger.exception("summary")
        hint = "Database அட்டவணைகள் இன்னும் உருவாக்கப்படவில்லை." if "does not exist" in str(e) else "Database பிழை."
        return jsonify({"success": False, "message": hint})


@app.get("/admin/api/libraries")
def admin_libraries():
    denied = admin_required_json()
    if denied:
        return denied
    try:
        rows = db.fetch_all("SELECT id, name, code, emails, lib_type, pay_center FROM libraries WHERE NOT is_office ORDER BY id")
    except Exception:
        return jsonify({"success": False, "message": "நூலகப் பட்டியலைப் படிக்க முடியவில்லை"})
    return jsonify({"success": True, "rows": [
        {"id": r["id"], "name": r["name"], "code": r["code"] or "", "emails": r["emails"],
         "type": r["lib_type"], "payCenter": r["pay_center"]} for r in rows]})


@app.get("/admin/template/<kind>.xlsx")
def admin_template(kind):
    if not session.get("admin"):
        return redirect("/admin")
    if kind not in TEMPLATE_XLSX:
        return Response("இல்லை", status=404)
    fname, data = build_template(kind)
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename={fname}"})


@app.get("/admin/api/import-coverage/<kind>")
def admin_import_coverage(kind):
    """தரவு ஏற்றப் பக்கங்களுக்கு: எந்த மாதம் முதல் எந்த மாதம் வரை தரவு உள்ளது (மாதம் வாரியாக எண்ணிக்கை)."""
    denied = admin_required_json()
    if denied:
        return denied
    if kind == "claims":
        sql = ("SELECT month_year, COUNT(*) AS n, COUNT(*) FILTER (WHERE approved) AS ok, "
               "COALESCE(SUM(approved_amount) FILTER (WHERE approved), 0) AS amt FROM claims c "
               "WHERE NOT EXISTS (SELECT 1 FROM libraries l WHERE l.name = c.library_name AND l.is_test) GROUP BY 1")
    elif kind == "receipts":
        sql = ("SELECT month_year, COUNT(*) AS n, COUNT(*) FILTER (WHERE status = 'approved') AS ok, "
               "COALESCE(SUM(total_amount) FILTER (WHERE status = 'approved'), 0) AS amt FROM library_receipts c "
               "WHERE NOT EXISTS (SELECT 1 FROM libraries l WHERE l.name = c.library_name AND l.is_test) GROUP BY 1")
    else:
        return _bad("தெரியாத வகை")
    try:
        rows = db.fetch_all(sql)
        libs = db.fetch_one("SELECT COUNT(*) AS n FROM libraries WHERE NOT is_test")["n"]
    except Exception:
        app.logger.exception("coverage %s", kind)
        return _bad("தரவைப் படிக்க முடியவில்லை (அட்டவணைகள் உருவாக்கப்படவில்லையா?)")
    rows = [r for r in rows if len(r["month_year"] or "") == 7]
    rows.sort(key=lambda r: (r["month_year"][3:], r["month_year"][:2]))
    return _ok(libraries=libs, rows=[{"month": r["month_year"], "count": r["n"], "approved": r["ok"],
                                      "amount": float(r["amt"])} for r in rows])


def _mkey(my):
    return (int(my[3:]), int(my[:2]))


def _fy_start_year(my):
    m, y = int(my[:2]), int(my[3:])
    return y if m >= 4 else y - 1


@app.get("/admin/api/missing")
def admin_missing():
    """விடுபாடு அறிக்கை: சில்லறை செலவினம் / வரவு / புள்ளி விவரம் பதிவு இல்லாத நூலகங்கள் × மாதங்கள்.
    kind = claims | receipts (பதிவு இல்லை அல்லது மொத்தம் 0) | stats ; fy = '2024-25' | 'all'. கணக்கிடப்படும் மாதங்கள்: நிதியாண்டில் முந்தைய மாதம் வரை (நடப்பு மாதம் முடியவில்லை)."""
    denied = admin_required_json()
    if denied:
        return denied
    kind, fy = request.args.get("kind", "claims"), request.args.get("fy", "all")
    if kind not in ("claims", "receipts", "stats"):
        return _bad("தெரியாத வகை")
    now = dt.datetime.now(IST)
    prev = (now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)
    cur_fy = now.year if now.month >= 4 else now.year - 1
    try:
        have = db.fetch_all("SELECT month_year FROM claims c WHERE NOT EXISTS (SELECT 1 FROM libraries l WHERE l.name = c.library_name AND l.is_test) "
                            "UNION SELECT month_year FROM library_receipts c WHERE NOT EXISTS (SELECT 1 FROM libraries l WHERE l.name = c.library_name AND l.is_test)")
        have = [r["month_year"] for r in have if len(r["month_year"] or "") == 7]
        first_fy = min([_fy_start_year(m) for m in have] + [cur_fy])
        libs = db.fetch_all("SELECT name, lib_type, pay_center, inactive_from FROM libraries WHERE NOT is_test ORDER BY id")
        fys = ["%d-%02d" % (y, (y + 1) % 100) for y in range(first_fy, cur_fy + 2)]    # இனி வரும் ஆண்டு உட்பட
        if fy == "all":
            start = min([_mkey(m) for m in have] + [(cur_fy, 4)]) if have else (cur_fy, 4)
            months, (y, m) = [], start
            while (y, m) <= prev:
                months.append("%02d/%d" % (m, y)); m += 1
                if m > 12:
                    m, y = 1, y + 1
        else:
            _, allm = _fy_months(fy)
            months = [x for x in allm if _mkey(x) <= prev]
        if kind == "claims":
            rows = db.fetch_all("SELECT library_name, month_year FROM claims WHERE month_year = ANY(%s)", (months,))
            bad = {(r["library_name"], r["month_year"]) for r in rows}
            missing = lambda lib, mo: (lib, mo) not in bad
        else:
            rows = db.fetch_all("SELECT library_name, month_year, total_amount, visitors, issues, book_usage FROM library_receipts "
                                "WHERE month_year = ANY(%s)", (months,))
            if kind == "receipts":
                # வரவுத் தொகை (மொத்தம்) 0-க்கு மேல் உள்ள பதிவு மட்டுமே 'வரவு பதிவு உள்ளது'; பதிவே இல்லாதவை அல்லது மொத்தம் 0 உள்ளவை விடுபாடு
                present = {(r["library_name"], r["month_year"]) for r in rows if r["total_amount"] and r["total_amount"] > 0}
                missing = lambda lib, mo: (lib, mo) not in present
            else:      # வரவுப் பதிவு உள்ளது; ஆனால் புள்ளி விவரம் 0
                zero = {(r["library_name"], r["month_year"]) for r in rows
                        if not (r["visitors"] and r["issues"] and r["book_usage"])}
                missing = lambda lib, mo: (lib, mo) in zero
    except Exception:
        app.logger.exception("missing report")
        return _bad("தரவைப் படிக்க முடியவில்லை")
    out, per_month, cells = [], {m: 0 for m in months}, 0
    for L in libs:
        act = [m for m in months if _lib_active_in(L["inactive_from"], m)]     # செயல்படாத மாதங்கள் கணக்கில் சேராது
        cells += len(act)
        ms = [m for m in act if missing(L["name"], m)]
        for m in ms:
            per_month[m] += 1
        if ms:
            out.append({"name": L["name"], "type": L["lib_type"], "payCenter": L["pay_center"], "months": ms})
    return _ok(fys=fys, fy=fy, months=months, libraries=len(libs), perMonth=[{"month": m, "missing": per_month[m]} for m in months],
               rows=out, cells=cells)


def admin_required_json():
    if not session.get("admin"):
        return jsonify({"success": False, "message": "Admin உள்நுழைவு தேவை"}), 401
    return None


@app.post("/admin/import/<kind>")
def admin_import_run(kind):
    denied = admin_required_json()
    if denied:
        return denied
    try:
        if kind == "schema":
            importer.do_schema()
            return jsonify({"success": True, "message": "Database அட்டவணைகள் தயார்", "skipped": [], "skipped_count": 0})
        if kind not in importer.IMPORTERS and kind != "leave_records":
            return jsonify({"success": False, "message": "தெரியாத வகை: " + kind}), 404
        f = request.files.get("file")
        raw = f.read() if f else b""
        if not raw:
            return jsonify({"success": False, "message": "கோப்பு எதுவும் வரவில்லை"})
        if kind == "leave":
            res = importer.do_leave(raw, (request.form.get("month") or "").strip())
        elif kind == "leave_records":
            import leave_import
            res = leave_import.do_leave_records(raw, dry=(request.form.get("dry") == "1"))
            return jsonify({"success": True, "message": res["message"],
                            "skipped": res["skipped"][:50], "skipped_count": len(res["skipped"])})
        else:
            res = importer.IMPORTERS[kind][0](raw)
        msg = f"{res['done']} பதிவுகள் ஏற்றப்பட்டன"
        if "inserted" in res:
            msg += f" (புதியவை {res['inserted']}, புதுப்பிக்கப்பட்டவை {res['updated']})"
        return jsonify({"success": True, "message": msg,
                        "skipped": res["skipped"][:50], "skipped_count": len(res["skipped"])})
    except ValueError as e:
        return jsonify({"success": False, "message": str(e)})
    except Exception as e:
        app.logger.exception("இறக்கம் தோல்வி: %s", kind)
        hint = "libraries அட்டவணை இல்லையெனில் முதலில் 'Database அட்டவணைகளை உருவாக்கு' அழுத்தவும்." \
            if "does not exist" in str(e) else ""
        return jsonify({"success": False, "message": "இறக்கம் தோல்வி. " + hint + " (" + type(e).__name__ + ")"})


# ------------------------------------------------------------------
#  Admin — நூலகம் / வகை / ஊதிய மையம்: சேர்க்க · திருத்த · நீக்க
# ------------------------------------------------------------------
LIST_TABLES = {"types": ("library_types", "lib_type"), "paycenters": ("pay_centers", "pay_center")}


def _ok(**kw):
    return jsonify({"success": True, **kw})


def _bad(msg):
    return jsonify({"success": False, "message": msg})


def _clean(v):
    return " ".join(str(v or "").split())


@app.get("/admin/api/lists")
def admin_lists():
    denied = admin_required_json()
    if denied:
        return denied
    out = {}
    for key, (table, col) in LIST_TABLES.items():
        rows = db.fetch_all(
            f"SELECT t.id, t.name, (SELECT COUNT(*) FROM libraries l WHERE btrim(l.{col}) = t.name) AS n "
            f"FROM {table} t ORDER BY t.id")
        out[key] = [{"id": r["id"], "name": r["name"], "count": r["n"]} for r in rows]
    return _ok(**out)


@app.post("/admin/api/list/<kind>/save")
def admin_list_save(kind):
    denied = admin_required_json()
    if denied:
        return denied
    if kind not in LIST_TABLES:
        return _bad("தெரியாத பட்டியல்")
    table, col = LIST_TABLES[kind]
    j = request.get_json(silent=True) or {}
    name = _clean(j.get("name"))
    if not name:
        return _bad("பெயரை உள்ளிடவும்.")
    lid = j.get("id")
    try:
        if lid:
            old = db.fetch_one(f"SELECT name FROM {table} WHERE id = %s", (int(lid),))
            if not old:
                return _bad("பதிவு கிடைக்கவில்லை.")

            def f(conn):
                with conn.cursor() as cur:
                    cur.execute(f"UPDATE {table} SET name = %s WHERE id = %s", (name, int(lid)))
                    # பெயர் மாற்றம் அந்த நூலகங்கள் அனைத்துக்கும் பொருந்தும்
                    cur.execute(f"UPDATE libraries SET {col} = %s WHERE btrim({col}) = %s", (name, old["name"]))
                    if kind == "types":
                        cur.execute("UPDATE claims SET library_type = %s WHERE btrim(library_type) = %s",
                                    (name, old["name"]))
            db.run(f)
        else:
            db.execute(f"INSERT INTO {table} (name) VALUES (%s)", (name,))
    except Exception as e:
        if "unique" in str(e).lower() or "duplicate" in str(e).lower():
            return _bad("இந்தப் பெயர் ஏற்கனவே உள்ளது.")
        app.logger.exception("list save")
        return _bad("சேமிக்க முடியவில்லை.")
    return _ok()


@app.post("/admin/api/list/<kind>/delete")
def admin_list_delete(kind):
    denied = admin_required_json()
    if denied:
        return denied
    if kind not in LIST_TABLES:
        return _bad("தெரியாத பட்டியல்")
    table, col = LIST_TABLES[kind]
    j = request.get_json(silent=True) or {}
    row = db.fetch_one(f"SELECT name FROM {table} WHERE id = %s", (int(j.get("id") or 0),))
    if not row:
        return _bad("பதிவு கிடைக்கவில்லை.")
    n = db.fetch_one(f"SELECT COUNT(*) AS n FROM libraries WHERE btrim({col}) = %s", (row["name"],))["n"]
    if n:
        return _bad(f"இதை {n} நூலகங்கள் பயன்படுத்துகின்றன — முதலில் அந்த நூலகங்களை மாற்றவும் / நீக்கவும்.")
    db.execute(f"DELETE FROM {table} WHERE name = %s", (row["name"],))
    return _ok()


@app.post("/admin/api/library/save")
def admin_library_save():
    """id இருந்தால் திருத்தம்; இல்லையெனில் புதிய நூலகம்."""
    denied = admin_required_json()
    if denied:
        return denied
    j = request.get_json(silent=True) or {}
    name = _clean(j.get("name"))
    code = _clean(j.get("code")).upper() or None
    emails = ",".join(e.strip() for e in str(j.get("emails") or "").lower().replace(";", ",").replace("\n", ",").split(",")
                      if e.strip())
    ltype, pay = _clean(j.get("type")), _clean(j.get("payCenter"))
    if not name:
        return _bad("நூலகப் பெயரை உள்ளிடவும்.")
    if emails and any("@" not in e for e in emails.split(",")):
        return _bad("மின்னஞ்சல் முகவரி சரியில்லை.")
    lid = int(j["id"]) if j.get("id") else None
    if db.fetch_one("SELECT 1 FROM libraries WHERE name = %s AND id IS DISTINCT FROM %s", (name, lid)):
        return _bad("இந்தப் பெயரில் நூலகம் ஏற்கனவே உள்ளது.")
    if code and db.fetch_one("SELECT 1 FROM libraries WHERE code = %s AND id IS DISTINCT FROM %s", (code, lid)):
        return _bad("இந்தக் குறியீடு வேறு நூலகத்துக்கு உள்ளது.")

    def f(conn):
        with conn.cursor() as cur:
            if ltype:
                cur.execute("INSERT INTO library_types (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (ltype,))
            if pay:
                cur.execute("INSERT INTO pay_centers (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (pay,))
            if lid:
                cur.execute("SELECT name FROM libraries WHERE id = %s", (lid,))
                old = cur.fetchone()
                if not old:
                    return False
                cur.execute("UPDATE libraries SET name=%s, code=%s, emails=%s, lib_type=%s, pay_center=%s WHERE id=%s",
                            (name, code, emails, ltype, pay, lid))
                if old[0] != name:      # ஏற்கனவே உள்ள contingent பதிவுகளும் புதிய பெயருடன் இணைந்திருக்க
                    cur.execute("UPDATE claims SET library_name = %s WHERE library_name = %s", (name, old[0]))
            else:
                cur.execute("INSERT INTO libraries (name, code, emails, lib_type, pay_center) "
                            "VALUES (%s,%s,%s,%s,%s)", (name, code, emails, ltype, pay))
        return True
    if not db.run(f):
        return _bad("நூலகம் கிடைக்கவில்லை.")
    return _ok()


@app.post("/admin/api/library/delete")
def admin_library_delete():
    denied = admin_required_json()
    if denied:
        return denied
    j = request.get_json(silent=True) or {}
    row = db.fetch_one("SELECT name FROM libraries WHERE id = %s", (int(j.get("id") or 0),))
    if not row:
        return _bad("நூலகம் கிடைக்கவில்லை.")
    claims = db.fetch_one("SELECT COUNT(*) AS n FROM claims WHERE library_name = %s", (row["name"],))["n"]
    if claims and not j.get("force"):
        return jsonify({"success": False, "needConfirm": True, "claims": claims,
                        "message": f"இந்த நூலகத்துக்கு {claims} contingent பதிவுகள் உள்ளன. நீக்கினாலும் அவை அழியாது; "
                                   f"ஆனால் நூலகப் பட்டியலில் இருந்து நீங்கும். தொடரவா?"})
    db.execute("DELETE FROM libraries WHERE id = %s", (int(j["id"]),))   # இணைப்பு / வாடகை / விடுப்பு தானாக நீங்கும்
    return _ok()


# ------------------------------------------------------------------
#  Admin — Vendor விவரம்: பட்டியல் · சேர்க்க / திருத்த · நீக்க
# ------------------------------------------------------------------
import re as _re
_PAN_RE = _re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_IFSC_RE = _re.compile(r"^[A-Z]{4}[0-9A-Z]{7}$")
_VENDOR_SELECT = "SELECT v.*, l.name AS lib_name, l.code AS lib_code FROM vendors v JOIN libraries l ON l.id = v.library_id "


def _vendor_json(r):
    return {"id": r["id"], "kind": r["kind"], "libraryId": r["library_id"], "library": r["lib_name"],
            "libraryCode": r["lib_code"] or "", "code": r["vendor_code"], "name": r["name"], "pan": r["pan_no"],
            "bank": r["bank_name"], "branch": r["branch"], "ifsc": r["ifsc"], "account": r["account_no"],
            "share": jnum(r["rent_share"])}


@app.get("/admin/api/vendors")
def admin_vendors():
    denied = admin_required_json()
    if denied:
        return denied
    where, params = [], []
    kind, lib = request.args.get("kind", ""), request.args.get("library", "")
    if kind in ("paper", "rent"):
        where.append("v.kind = %s")
        params.append(kind)
    if lib.isdigit():
        where.append("v.library_id = %s")
        params.append(int(lib))
    sql = _VENDOR_SELECT + ("WHERE " + " AND ".join(where) + " " if where else "") + "ORDER BY l.id, v.kind, v.id"
    try:
        rows = db.fetch_all(sql, tuple(params))
    except Exception:
        app.logger.exception("vendors list")
        return _bad("Vendor பட்டியலைப் படிக்க முடியவில்லை — Render-ஐ மீண்டும் தொடங்கி (Restart) முயலவும்.")
    return _ok(rows=[_vendor_json(r) for r in rows])


@app.post("/admin/api/vendor/save")
def admin_vendor_save():
    denied = admin_required_json()
    if denied:
        return denied
    j = request.get_json(silent=True) or {}
    vid = int(j["id"]) if j.get("id") else None
    kind = _clean(j.get("kind"))
    try:
        lib_id = int(j.get("libraryId") or 0)
    except ValueError:
        lib_id = 0
    code = "".join(str(j.get("code") or "").split()).upper()
    name = _clean(j.get("name"))
    pan = _clean(j.get("pan"))
    ifsc = _clean(j.get("ifsc"))
    account = "".join(str(j.get("account") or "").replace("-", "").split())
    bank, branch = _clean(j.get("bank")), _clean(j.get("branch"))
    share = to_num(j.get("share"))
    if not vid and kind not in ("paper", "rent"):
        return _bad("Vendor வகை சரியில்லை.")
    if not db.fetch_one("SELECT 1 FROM libraries WHERE id = %s", (lib_id,)):
        return _bad("நூலகத்தைத் தேர்ந்தெடுக்கவும்.")
    if not code:
        return _bad("Vendor Code உள்ளிடவும்.")
    if not name:
        return _bad("Vendor பெயரை உள்ளிடவும்.")

    def f(conn):
        with conn.cursor() as cur:
            k = kind
            if vid:
                cur.execute("SELECT kind, vendor_code FROM vendors WHERE id = %s", (vid,))
                old = cur.fetchone()
                if not old:
                    return None
                k = old[0]
            cur.execute("SELECT 1 FROM vendors WHERE kind = %s AND library_id = %s AND vendor_code = %s "
                        "AND id IS DISTINCT FROM %s", (k, lib_id, code, vid))
            if cur.fetchone():
                return "dup"
            if vid:
                cur.execute("UPDATE vendors SET library_id=%s, vendor_code=%s, name=%s, pan_no=%s, bank_name=%s, branch=%s, "
                            "ifsc=%s, account_no=%s, rent_share=%s, updated_at=now() WHERE id=%s",
                            (lib_id, code, name, pan, bank, branch, ifsc, account, share, vid))
                if j.get("applyAll"):      # அதே Vendor Code உள்ள மற்ற நூலகப் பதிவுகளிலும் வங்கி விவரம் புதுப்பிப்பு
                    cur.execute("UPDATE vendors SET name=%s, pan_no=%s, bank_name=%s, branch=%s, ifsc=%s, account_no=%s, "
                                "updated_at=now() WHERE kind=%s AND vendor_code=%s AND id<>%s",
                                (name, pan, bank, branch, ifsc, account, k, old[1], vid))
                    return cur.rowcount
                return 0
            cur.execute("INSERT INTO vendors (kind, library_id, vendor_code, name, pan_no, bank_name, branch, ifsc, account_no, rent_share) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", (k, lib_id, code, name, pan, bank, branch, ifsc, account, share))
            return 0
    res = db.run(f)
    if res is None:
        return _bad("Vendor பதிவு கிடைக்கவில்லை.")
    if res == "dup":
        return _bad("இந்த நூலகத்துக்கு இதே Vendor Code ஏற்கனவே உள்ளது.")
    return _ok(others=res)


@app.post("/admin/api/vendor/delete")
def admin_vendor_delete():
    denied = admin_required_json()
    if denied:
        return denied
    j = request.get_json(silent=True) or {}
    vid = int(j.get("id") or 0)
    if j.get("allCode"):        # Vendor-க்குத் தொகை செலுத்தும் அறிக்கை: அதே Vendor Code உள்ள எல்லா நூலகப் பதிவுகளும் நீங்கும்
        db.execute("DELETE FROM vendors WHERE (kind, vendor_code) IN (SELECT kind, vendor_code FROM vendors WHERE id = %s)", (vid,))
    else:
        db.execute("DELETE FROM vendors WHERE id = %s", (vid,))
    return _ok()


@app.post("/admin/api/vendor/copy")
def admin_vendor_copy():
    """ஒரு நூலகத்தின் Vendor-களைத் தேர்ந்த மற்றொரு நூலகத்துக்கும் நகலெடுக்கும் (ஒரு vendor பல நூலகங்களுக்கு வழங்கும்போது).
    இலக்கு நூலகத்தில் அதே Vendor Code ஏற்கனவே இருந்தால் தவிர்க்கப்படும்."""
    denied = admin_required_json()
    if denied:
        return denied
    j = request.get_json(silent=True) or {}
    kind = _clean(j.get("kind"))
    try:
        to_id = int(j.get("toLibraryId") or 0)
        ids = [int(x) for x in (j.get("vendorIds") or [])]
    except (TypeError, ValueError):
        return _bad("கோரிக்கை சரியில்லை.")
    if kind not in ("paper", "rent"):
        return _bad("Vendor வகை சரியில்லை.")
    if not db.fetch_one("SELECT 1 FROM libraries WHERE id = %s", (to_id,)):
        return _bad("இலக்கு நூலகத்தைத் தேர்ந்தெடுக்கவும்.")
    if not ids:
        return _bad("நகலெடுக்க வேண்டிய Vendor-ஐத் தேர்ந்தெடுக்கவும்.")

    def f(conn):
        copied = skipped = 0
        with conn.cursor() as cur:
            cur.execute("SELECT vendor_code, name, pan_no, bank_name, branch, ifsc, account_no, rent_share, library_id "
                        "FROM vendors WHERE kind = %s AND id = ANY(%s)", (kind, ids))
            for v in cur.fetchall():
                if v[8] == to_id:
                    skipped += 1
                    continue
                cur.execute("INSERT INTO vendors (kind, library_id, vendor_code, name, pan_no, bank_name, branch, ifsc, account_no, rent_share) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (kind, library_id, vendor_code) DO NOTHING",
                            (kind, to_id, v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]))
                if cur.rowcount:
                    copied += 1
                else:
                    skipped += 1
        return copied, skipped
    res = db.run(f)
    copied, skipped = res if res else (0, 0)
    return _ok(copied=copied, skipped=skipped)


# தனித்த நூலக வரவின Module — பழைய சில்லறை செலவின RPC/பக்கங்களை மாற்றாது.
from receipts_module import receipts as receipts_blueprint, register_rpc as _register_receipt_rpc
app.register_blueprint(receipts_blueprint)
_register_receipt_rpc(RPC)

# பணியாளர் விடுப்பு மேலாண்மை (தனித்த Module)
from leave_module import leave as leave_blueprint
app.register_blueprint(leave_blueprint)
from leave_apply import leave_apply as leave_apply_blueprint      # நிரந்தரப் பணியாளர் விடுப்பு விண்ணப்பம் (PDF / Brevo மின்னஞ்சல்)
app.register_blueprint(leave_apply_blueprint)


@app.get("/admin/help/<name>.pdf")
def admin_help(name):
    if not session.get("admin"):
        return redirect("/")
    return send_from_directory(os.path.join(app.root_path, "help_admin"), name + ".pdf", as_attachment=True)


@app.get("/healthz")
def healthz():
    return "ok"


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", "5000")))
