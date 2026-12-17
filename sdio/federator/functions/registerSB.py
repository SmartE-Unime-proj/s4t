"""registerSB: add or refresh a SuperBroker in the federation."""
from sdio_common import fed_db


def main(ipSuperBroker, superBrokerName, superBrokerDomain, **kwargs):
    db = None
    try:
        db = fed_db()
        cur = db.cursor()
        cur.execute("SELECT name FROM superbrokers WHERE name = %s", (superBrokerName,))
        if not cur.fetchall():
            cur.execute(
                "INSERT IGNORE INTO superbrokers (ip, name, domain) VALUES (%s, %s, %s)",
                (ipSuperBroker, superBrokerName, superBrokerDomain))
        else:
            cur.execute(
                "UPDATE superbrokers SET ip = %s, domain = %s, status = 'active' WHERE name = %s",
                (ipSuperBroker, superBrokerDomain, superBrokerName))
        db.commit()
        return "SuperBroker Registration Completed Successfully"
    except Exception as e:
        return str(e)
    finally:
        if db is not None:
            db.close()
