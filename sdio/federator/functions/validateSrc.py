"""validateSrc: resolve the source SuperBroker and the fully-qualified topic.

Either the topic already starts with a registered domain and the source SB is
named (-> getSBIP), or the topic is bare and the federation is searched
(-> discoverSBTopic).
"""
import json

from sdio_common import FUNCTION_IDS, call_function, fed_db


def _result(code, ip="", topic=""):
    return json.dumps({"res": code, "srcSBIP": ip, "Topic": topic})


def main(srcSBName, destSBName, Topic, **kwargs):
    if not Topic:
        return _result(-1)
    domain = Topic.split(".")[0]
    domain_ok = False
    if domain:
        domain_ok = call_function(FUNCTION_IDS["confirmSBDomain"], {"SBDomain": domain}).get("res") == 0
    if domain_ok and srcSBName:
        r = call_function(FUNCTION_IDS["getSBIP"], {"SBName": srcSBName})
        if r.get("res") == 0:
            return _result(0, r["SBIP"], Topic)
        return _result(-1)
    if domain_ok:
        # The topic is already fully qualified but the caller did not say which
        # SuperBroker owns it: the domain identifies it (the original fell
        # through to discovery here and searched for "<domain>.<domain>.<topic>").
        db = fed_db()
        try:
            cur = db.cursor()
            cur.execute("SELECT ip FROM superbrokers WHERE domain = %s", (domain,))
            row = cur.fetchone()
        finally:
            db.close()
        if row:
            return _result(0, str(row[0]), Topic)
        return _result(-1)
    r = call_function(FUNCTION_IDS["discoverSBTopic"], {"destSBName": destSBName, "Topic": Topic})
    if r.get("res") == 0:
        return _result(0, r["srcSBIP"], r["Topic"])
    return _result(-1)
