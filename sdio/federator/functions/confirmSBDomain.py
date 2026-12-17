"""confirmSBDomain: is this domain owned by a registered SuperBroker?"""
import json

from sdio_common import fed_db


def main(SBDomain, **kwargs):
    code = -1
    db = None
    try:
        db = fed_db()
        cur = db.cursor()
        cur.execute("SELECT name FROM superbrokers WHERE domain = %s", (SBDomain,))
        rows = cur.fetchall()
        if rows and str(rows[0][0]):
            code = 0
    except Exception:
        code = -2
    finally:
        if db is not None:
            db.close()
    return json.dumps({"res": code})
