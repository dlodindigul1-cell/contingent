"""Admin அமைக்கும் நூலகர் பதிவுத் தேதிகள் (எல்லா மாதங்களுக்கும் பொது). கடைசி வரிசையே நடப்பு அமைப்பு; முந்தையவை வரலாறு."""
import json
import db

DEFAULTS = {"reg_from": 16, "reg_to": 20, "vch_from": 16, "vch_to": 20,
            "dl_casual": 3, "dl_religious": 3, "dl_earned": 5, "dl_medical": 5}
_TABLE = ("CREATE TABLE IF NOT EXISTS date_settings (id SERIAL PRIMARY KEY, data JSONB NOT NULL, "
          "changed_by TEXT NOT NULL DEFAULT '', changed_at TIMESTAMPTZ NOT NULL DEFAULT now())")


def get():
    try:
        r = db.fetch_one("SELECT data FROM date_settings ORDER BY id DESC LIMIT 1")
    except Exception:          # அட்டவணை இன்னும் இல்லை
        r = None
    return dict(DEFAULTS, **((r or {}).get("data") or {}))


def save(values, who):
    try:
        v = {k: int(values[k]) for k in DEFAULTS}
    except (KeyError, TypeError, ValueError):
        return "எல்லாக் கட்டங்களிலும் எண் உள்ளிடவும்."
    if not (1 <= v["reg_from"] <= v["reg_to"] <= 31 and 1 <= v["vch_from"] <= v["vch_to"] <= 31):
        return "தேதி 1 – 31 ஆக இருக்க வேண்டும்; தொடக்க நாள் முடிவு நாளுக்குப் பின் இருக்கக் கூடாது."
    if not all(0 <= v[k] <= 60 for k in v if k.startswith("dl_")):
        return "காலக்கெடு 0 – 60 நாட்களுக்குள் இருக்க வேண்டும்."
    db.execute(_TABLE)
    db.execute("INSERT INTO date_settings (data, changed_by) VALUES (%s, %s)", (json.dumps(v), who))
    return ""


def fill(html):
    d = get()
    for key, mark in (("reg_from", "__RF__"), ("reg_to", "__RT__"), ("vch_from", "__VF__"), ("vch_to", "__VT__")):
        html = html.replace(mark, str(d[key]))
    return html
