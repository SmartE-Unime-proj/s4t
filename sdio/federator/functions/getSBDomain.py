"""getSBDomain: look up the domain of a SuperBroker by name."""
import json

from sdio_common import fed_db


def main(SBName, **kwargs):
    code, value = -1, ""
    db = None
    try:
        db = fed_db()
        cur = db.cursor()
        cur.execute("SELECT domain FROM superbrokers WHERE name = %s", (SBName,))
        rows = cur.fetchall()
        if rows:
            code, value = 0, str(rows[0][0])
    except Exception:
        code = -2
    finally:
        if db is not None:
            db.close()
    return json.dumps({"res": code, "SBDomain": value})
