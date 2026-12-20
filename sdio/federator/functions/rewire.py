"""rewire: ask the source SuperBroker to forward a topic to a destination.

validateDest -> validateSrc -> SuperBroker /requestDataForwarding. Returns the
SuperBroker's `res` code as a string (0 = accepted), or a short reason.
"""
import json

from sdio_common import FUNCTION_IDS, call_function, sb_post


def main(topic, srcSBName, destSBName, destBrokerName, destTopic, **kwargs):
    try:
        d = call_function(FUNCTION_IDS["validateDest"], {
            "destSBName": destSBName, "destBrokerName": destBrokerName, "destTopic": destTopic})
        if d.get("res") != 0 or not (d.get("destSBIP") and d.get("destBrokerName") and d.get("destTopic")):
            return "Destination invalid"
        s = call_function(FUNCTION_IDS["validateSrc"], {
            "srcSBName": srcSBName or "", "destSBName": destSBName, "Topic": topic})
        if s.get("res") != 0:
            return "Source invalid"
        r = sb_post(s["srcSBIP"], "/requestDataForwarding", {
            "Topic": s["Topic"], "DestSBIP": d["destSBIP"],
            "DestBrokerName": d["destBrokerName"], "DestTopic": d["destTopic"]})
        return str(r.get("res"))
    except Exception as e:
        return str(e)
