"""
Shared helpers for the SDIO federator and its functions.

The original SDIO functions each opened their own MariaDB connection with an
address, port and password typed into the file, and called the federator and
the SuperBrokers on fixed IPs. Everything that varies between deployments is
read from the environment here instead, so the same files run on a laptop, in
the compose overlay (docker-compose.sdio.yml) and on a real federation.

The functions themselves keep the contract they always had: a module with a
`main(**kwargs)` that returns a string, which the federator's /v1/executions/
endpoint wraps as {"result": "{\\"output\\": <that string>}"}.
"""

import json
import os
import uuid

import pymysql
import requests

# --------------------------------------------------------------------------
# Function registry. The ids are the ones mock_federator.py always used, so a
# client written against it keeps working. `rewire` was missing from that
# table (it was only ever reached by name on the real serverless platform);
# its id is derived, so it is the same on every machine.
# --------------------------------------------------------------------------
FUNCTION_IDS = {
    "registerSB": "60a16cf5-2ccd-4cb0-9e18-64dca9550331",
    "getSBIP": "666eea17-660b-4295-9f7b-86c1ade9de81",
    "getSBDomain": "023fae17-8320-493e-84c4-67ca6924a122",
    "confirmSBDomain": "1c75a9e3-a446-4e12-a5a9-c6a0561b70b1",
    "discoverSBTopic": "14f50e46-095e-4f98-8fd6-3b785a062bc7",
    "validateSrc": "4874a392-cd03-472f-b533-88b427bce1b7",
    "validateDest": "a0fcc435-6f47-4883-bcc3-b50d715add21",
    "rewire": str(uuid.uuid5(uuid.NAMESPACE_DNS, "rewire.sdio.s4t")),
}

FUNCTION_FILES = {
    "registerSB": "functions/registerSB.py",
    "getSBIP": "functions/getSBIP.py",
    "getSBDomain": "functions/getSBDomain.py",
    "confirmSBDomain": "functions/confirmSBDomain.py",
    "discoverSBTopic": "functions/discoverSBTopic.py",
    "validateSrc": "functions/validateSrc.py",
    "validateDest": "functions/validateDest.py",
    "rewire": "functions/rewire.py",
}


def env(name, default=None):
    value = os.environ.get(name)
    return default if value in (None, "") else value


def federator_url():
    """Where the functions call each other (validateSrc -> discoverSBTopic...)."""
    return env("FEDERATOR_URL", "http://127.0.0.1:7070").rstrip("/")


def sb_port():
    """Port every SuperBroker listens on (9101 in the original)."""
    return int(env("SB_PORT", "9101"))


def sb_timeout():
    return float(env("SB_TIMEOUT", "5"))


def fed_db():
    """A connection to the federator database (feddb)."""
    return pymysql.connect(
        host=env("FEDDB_HOST", "127.0.0.1"),
        port=int(env("FEDDB_PORT", "3306")),
        user=env("FEDDB_USER", "federator"),
        password=env("FEDDB_PASSWORD", "password"),
        database=env("FEDDB_NAME", "feddb"),
        charset="utf8mb4",
        connect_timeout=5,
    )


def call_function(function_id, payload):
    """Invoke another federator function over HTTP and unwrap its output.

    Returns the function's own return value, already JSON-decoded when the
    function returns JSON (every function except registerSB and rewire does).
    """
    r = requests.post(
        federator_url() + "/v1/executions/",
        headers={"content-type": "application/json"},
        json={"function_id": function_id, "input": json.dumps(payload)},
        timeout=sb_timeout() + 5,
    )
    r.raise_for_status()
    output = json.loads(r.json()["result"])["output"]
    try:
        return json.loads(output)
    except (TypeError, ValueError):
        return output


def sb_post(ip, path, body=None, params=None):
    """POST to a SuperBroker; returns the decoded JSON body."""
    r = requests.post(
        "http://%s:%d%s" % (ip, sb_port(), path),
        json=body, params=params,
        headers={"content-type": "application/json"},
        timeout=sb_timeout(),
    )
    return r.json()


def sb_get(ip, path, params=None):
    r = requests.get("http://%s:%d%s" % (ip, sb_port(), path),
                     params=params, timeout=sb_timeout())
    r.raise_for_status()
    return r.json()
