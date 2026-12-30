#!/usr/bin/env python3
"""
bearing_ml.py - connect the bearing prediction container to this deployment.

Runs on the host, from the repository root, standard library only.

    setup                 create the model's Keystone account and conf_ml/bearing.env
    add <board uuid>      start predicting for a board
    status [board uuid]   what the model is doing, and its last error
    demo <board uuid>     follow an accelerated replay (s4t_mock_board.py --fast):
                          start the replay, then run this within 10 s. Clears
                          the board's history and polls quickly until it ends.
    pause / resume <uuid>
    recalibrate <uuid>    forget the board's history (for a second replay: start
                          the replay first, then run this straight away)
    remove <uuid>         stop and forget the board; the twin is left as it is

`setup` needs a running Keystone and the admin credentials in .env. It is safe
to repeat: it keeps the password already in conf_ml/bearing.env. The account
gets only the role twin_predictor, so it can write predictions but cannot set
desired values on a machine.
"""

import argparse
import json
import os
import pathlib
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / "conf_ml" / "bearing.env"
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
ROLE = "twin_predictor"
PROFILE = "s4t"
# Addresses as seen from INSIDE the Docker network: Keystone is 5000 there,
# 5001 is only its port on the host.
IDENTITY_URL = "http://keystone:5000/v3/auth/tokens"
TWIN_URL = "http://s4t-twin-api:8892"
POLL = 5            # seconds; a real reading arrives every minute
POLL_DEMO = 0.2     # the --fast replay sends one a second


class Failure(Exception):
    pass


def read_env(path):
    env = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return env
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) > 1 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            env[k.strip()] = v
    return env


def http(method, url, body=None, headers=None, allow=()):
    """(status, headers, json). Raises Failure unless 2xx or in `allow`."""
    req = urllib.request.Request(
        url, method=method, data=None if body is None else json.dumps(body).encode(),
        headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw, code, hdrs = r.read(), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, code, hdrs = e.read(), e.code, e.headers
    except (urllib.error.URLError, OSError) as e:
        raise Failure("cannot reach %s: %s" % (url, getattr(e, "reason", e)))
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {"text": raw.decode(errors="replace")[:300]}
    if not 200 <= code < 300 and code not in allow:
        raise Failure("%s %s answered %s: %s" % (method, url, code, json.dumps(data)[:300]))
    return code, hdrs, data


# ------------------------------------------------------------------- setup
def setup(a):
    env = read_env(ROOT / ".env")
    password = os.environ.get("OS_PASSWORD") or env.get("OS_PASSWORD")
    if not password:
        raise Failure("OS_PASSWORD is not in .env or the environment")
    user = env.get("OS_USERNAME", "admin")
    project = env.get("OS_PROJECT_NAME", "admin")
    udom = env.get("OS_USER_DOMAIN_NAME", "Default")
    pdom = env.get("OS_PROJECT_DOMAIN_NAME", "Default")
    base = a.keystone.rstrip("/") + "/v3"

    _, hdrs, body = http("POST", base + "/auth/tokens", {"auth": {
        "identity": {"methods": ["password"], "password": {"user": {
            "name": user, "domain": {"name": udom}, "password": password}}},
        "scope": {"project": {"name": project, "domain": {"name": pdom}}}}})
    auth = {"X-Auth-Token": hdrs["X-Subject-Token"]}
    project_id = body["token"]["project"]["id"]
    domain_id = body["token"]["user"]["domain"]["id"]

    def find(kind, **query):
        _, _, data = http("GET", "%s/%s?%s" % (base, kind, urllib.parse.urlencode(query)),
                          headers=auth)
        return data[kind][0]["id"] if data.get(kind) else None

    role = find("roles", name=ROLE)
    if not role:
        role = http("POST", base + "/roles", {"role": {"name": ROLE}}, auth)[2]["role"]["id"]
        print("created role %s" % ROLE)

    old = read_env(ENV_FILE)
    try:
        ml_password = json.loads(old["S4T_AUTH_PROFILES"])[PROFILE]["password"]
    except (KeyError, ValueError):
        ml_password = secrets.token_hex(24)
    api_key = old.get("ADMIN_API_KEY") or secrets.token_hex(32)
    profile = {"identity_url": IDENTITY_URL, "base_url": TWIN_URL,
               "username": a.user, "password": ml_password, "project_name": project,
               "user_domain_name": udom, "project_domain_name": pdom}

    # The file first: if Keystone then fails, a repeat uses the same password.
    ENV_FILE.parent.mkdir(exist_ok=True)
    fd = os.open(str(ENV_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Written by scripts/bearing_ml.py setup. Secrets: never commit.\n"
                "ADMIN_API_KEY=%s\nS4T_AUTH_PROFILES='%s'\n"
                % (api_key, json.dumps({PROFILE: profile})))

    uid = find("users", name=a.user, domain_id=domain_id)
    if uid:
        http("PATCH", "%s/users/%s" % (base, uid), {"user": {"password": ml_password}}, auth)
        print("user %s already exists; its password now matches the file" % a.user)
    else:
        uid = http("POST", base + "/users", {"user": {
            "name": a.user, "domain_id": domain_id, "password": ml_password,
            "description": "Bearing prediction model (service account)"}},
            auth)[2]["user"]["id"]
        print("created user %s" % a.user)
    http("PUT", "%s/projects/%s/users/%s/roles/%s" % (base, project_id, uid, role), None, auth)
    print("%s has role %s in project %s" % (a.user, ROLE, project))
    print("wrote %s" % ENV_FILE.relative_to(ROOT))
    print("If the container is already running, recreate it: docker compose ... up -d bearing-ml")


# ------------------------------------------------------------------ boards
def ml(a, method, path, body=None, allow=()):
    key = read_env(ENV_FILE).get("ADMIN_API_KEY")
    if not key:
        raise Failure("%s is missing: run `setup` first" % ENV_FILE.relative_to(ROOT))
    code, _, data = http(method, a.url.rstrip("/") + path, body, {"X-API-Key": key}, allow)
    return code, data


def show(t):
    p = t.get("latest_prediction") or {}
    print("%s  %s%s" % (t["config"]["twin_id"], t.get("integration_status"),
                        "" if t["config"].get("enabled") else "  (paused)"))
    if p:
        score = p.get("late_life_probability")
        print("    readings %s/%s   %s%s" % (
            p.get("history_count"), p.get("history_required"),
            p.get("prediction") or "no prediction yet",
            "" if score is None else "   score %.4f" % score))
    print("    published %s   pending %s   rejected %s" % (
        t.get("published_results"), t.get("pending_publications"),
        t.get("rejected_publications")))
    if t.get("last_error"):
        print("    last error: %s" % t["last_error"])
        if "422" in t["last_error"]:
            print("    (the twin does not report `timestamp` and all 33 `features`)")
        elif "404" in t["last_error"]:
            print("    (no twin for this board)")


def boards(a):
    if a.cmd == "status" and not a.board:
        rows = ml(a, "GET", "/twins")[1]
        if not rows:
            print("no board registered: python3 scripts/bearing_ml.py add <board uuid>")
        for t in rows:
            show(t)
        return
    # The model accepts only the canonical lowercase form.
    board = a.board.lower()
    if not UUID.match(board):
        raise Failure("not a board uuid: %s" % a.board)
    path = "/twins/" + board
    if a.cmd == "demo":
        demo(a, board)
    elif a.cmd == "add":
        code, t = ml(a, "POST", "/twins", {
            "twin_id": board, "base_url": TWIN_URL, "auth_ref": PROFILE,
            "poll_seconds": POLL, "enabled": True}, allow=(409,))
        if code == 409:
            print("already registered")
            t = ml(a, "GET", path)[1]
        show(t)
    elif a.cmd == "status":
        show(ml(a, "GET", path)[1])
    elif a.cmd in ("pause", "resume"):
        show(ml(a, "PATCH", path, {"enabled": a.cmd == "resume"})[1])
    elif a.cmd == "recalibrate":
        show(ml(a, "POST", path + "/recalibrate")[1])
    elif a.cmd == "remove":
        ml(a, "DELETE", path)
        print("removed %s from the model; the twin keeps its last prediction" % board)


def demo(a, board):
    """Fast polling and a clean history, then one line per new prediction."""
    path = "/twins/" + board
    ml(a, "POST", "/twins", {"twin_id": board, "base_url": TWIN_URL, "auth_ref": PROFILE,
                             "poll_seconds": POLL_DEMO, "enabled": False}, allow=(409,))
    # Paused while clearing, so nothing is read between the two steps.
    ml(a, "PATCH", path, {"enabled": False})
    ml(a, "POST", path + "/recalibrate")
    ml(a, "PATCH", path, {"enabled": True, "poll_seconds": POLL_DEMO})
    print("following %s, Ctrl-C to stop" % board)
    seen = seen_error = None
    count = 0
    last = time.time()
    try:
        # The first reading is held for 10 s, later ones come every second.
        while time.time() - last < a.idle:
            t = ml(a, "GET", path)[1]
            p = t.get("latest_prediction") or {}
            if t.get("last_error") != seen_error:
                seen_error = t.get("last_error")
                if seen_error:
                    print("model error: %s" % seen_error)
            if p and p["timestamp"] != seen:
                seen, last, count = p["timestamp"], time.time(), p["accepted_snapshots"]
                score = p.get("late_life_probability")
                print("%3d  %s  %s%s" % (
                    count, p["timestamp"][:19],
                    p.get("prediction") or "collecting %s of %s" % (
                        p["history_count"], p["history_required"]),
                    "" if score is None else "  %.4f" % score))
                if p.get("gap_detected"):
                    print("     A READING WAS MISSED: the 20-reading window restarted here")
            time.sleep(0.2)
        print("no new reading for %g s: %d readings used" % (a.idle, count))
    except KeyboardInterrupt:
        print()
    finally:
        ml(a, "PATCH", path, {"poll_seconds": POLL})
        print("polling is back to every %g s" % POLL)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    port = os.environ.get("BEARING_ML_PORT") or read_env(ROOT / ".env").get(
        "BEARING_ML_PORT") or "18090"
    p.add_argument("--keystone", default="http://localhost:5001", help="Keystone, from this host")
    p.add_argument("--url", default="http://127.0.0.1:" + port, help="the model, from this host")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--user", default="bearing-ml", help="Keystone account name")
    for name in ("add", "pause", "resume", "recalibrate", "remove"):
        sub.add_parser(name).add_argument("board")
    d = sub.add_parser("demo")
    d.add_argument("board")
    d.add_argument("--idle", type=float, default=20, help="stop after this many quiet seconds")
    sub.add_parser("status").add_argument("board", nargs="?")
    a = p.parse_args(argv)
    try:
        setup(a) if a.cmd == "setup" else boards(a)
    except Failure as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
