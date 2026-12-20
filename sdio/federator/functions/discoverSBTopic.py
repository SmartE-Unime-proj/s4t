"""discoverSBTopic: find which SuperBroker (other than the destination's) owns a topic.

Each candidate SuperBroker is asked whether `<its domain>.<Topic>` exists. An
unreachable SuperBroker is skipped instead of aborting the whole discovery
(the original crashed on the first one that was down).
"""
import json

from sdio_common import fed_db, sb_post


def main(destSBName, Topic, **kwargs):
    code, src_ip, topic_v = -1, "", ""
    db = None
    try:
        db = fed_db()
        cur = db.cursor()
        cur.execute("SELECT domain, ip FROM superbrokers WHERE name != %s", (destSBName,))
        for domain, ip in cur.fetchall():
            comp = "%s.%s" % (domain, Topic)
            try:
                res = sb_post(ip, "/checkTopic", {"topic": comp})
            except Exception:
                continue
            if res.get("res") == 0:
                code, src_ip, topic_v = 0, ip, comp
                break
    except Exception:
        code = -2
    finally:
        if db is not None:
            db.close()
    return json.dumps({"res": code, "srcSBIP": src_ip, "Topic": topic_v})
