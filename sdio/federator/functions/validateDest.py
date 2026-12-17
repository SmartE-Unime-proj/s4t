"""validateDest: check destination SB, broker and topic.

Result contract (kept from the original): res 0 plus destSBIP means the SB
exists; destBrokerName / destTopic are only filled in when they validate, and
rewire refuses to go on unless all three are non-empty.
"""
import json

from sdio_common import FUNCTION_IDS, call_function, sb_post


def _result(code, ip="", broker="", topic=""):
    return json.dumps({"res": code, "destSBIP": ip, "destBrokerName": broker, "destTopic": topic})


def main(destSBName, destBrokerName, destTopic, **kwargs):
    if not (destSBName and destBrokerName and destTopic):
        return _result(-1)
    ip = call_function(FUNCTION_IDS["getSBIP"], {"SBName": destSBName})
    if ip.get("res") != 0:
        return _result(-1)
    dest_ip = ip["SBIP"]
    try:
        if sb_post(dest_ip, "/checkBroker", {"BrokerName": destBrokerName}).get("res") != 0:
            return _result(0, dest_ip)
        dom = call_function(FUNCTION_IDS["getSBDomain"], {"SBName": destSBName})
        if dom.get("res") != 0 or destTopic.split(".")[0] != dom["SBDomain"]:
            return _result(0, dest_ip, destBrokerName)
        # the destination topic must not exist yet
        if sb_post(dest_ip, "/checkTopic", {"topic": destTopic}).get("res") != 0:
            return _result(0, dest_ip, destBrokerName, destTopic)
        return _result(0, dest_ip, destBrokerName)
    except Exception:
        return _result(-2, dest_ip)
