#!/usr/bin/env python3
"""
verify_bearing.py - send the 52 demo readings through the LIVE stack and check
that the same numbers come out at every step.

    CSV -> simulated board -> bridge -> twin -> model -> twin -> audit log -> Horizon

Runs on the host, from the repository root, standard library only, about 80 s:

    python3 scripts/verify_bearing.py <test board uuid>

It replaces the prediction on that board's twin and clears the model's history
for it, so use a test board. Nothing is deleted from the audit log.
"""

import csv
import json
import pathlib
import subprocess
import sys
import urllib.parse
from datetime import datetime

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bearing_ml as bm                                             # noqa: E402

# What the model must answer, from its own reference files.
EXPECTED = {20: ("earlier_life", 0.1468923798943695),
            41: ("late_life_warning", 0.5245148537508182)}
FAILED = 0


def check(label, good, detail=""):
    global FAILED
    FAILED += not good
    print("  %s  %s%s" % ("PASS" if good else "FAIL", label,
                          "" if good or not detail else "\n        " + str(detail)))
    return good


def when(ts):
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()


def docker(*args, **kw):
    return subprocess.run(("docker",) + args, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True, **kw)


def main():
    if len(sys.argv) != 2 or not bm.UUID.match(sys.argv[1].lower()):
        print(__doc__)
        return 2
    board = sys.argv[1].lower()
    env = bm.read_env(bm.ROOT / ".env")
    profile = json.loads(bm.read_env(bm.ENV_FILE)["S4T_AUTH_PROFILES"])[bm.PROFILE]
    with open(str(HERE / "bearing_demo_input.csv"), newline="") as f:
        sent = [{k: float(v) for k, v in r.items() if k != "timestamp"}
                for r in csv.DictReader(f)]
    n = len(sent)

    print("1. The stack")
    for c in ("s4t-ditto-bridge", "s4t-twin-api", "s4t-audit-logger", "bearing-ml"):
        s = docker("inspect", "-f", "{{.State.Health.Status}}", c).stdout.strip()
        check("%s is healthy" % c, s == "healthy", s)
    _, hdrs, _ = bm.http("POST", "http://localhost:5001/v3/auth/tokens", {"auth": {
        "identity": {"methods": ["password"], "password": {"user": {
            "name": profile["username"], "password": profile["password"],
            "domain": {"name": profile["user_domain_name"]}}}},
        "scope": {"project": {"name": profile["project_name"],
                              "domain": {"name": profile["project_domain_name"]}}}}})
    token = {"X-Auth-Token": hdrs["X-Subject-Token"]}
    status_url = "http://localhost:%s/twin/%s/status" % (
        env.get("TWIN_API_EXTERNAL_PORT") or 8892, board)
    code = bm.http("GET", status_url, headers=token, allow=(404,))[0]
    if not check("the board has a twin", code == 200, "no twin s4t:%s" % board) or FAILED:
        return 1

    print("\n2. The replay, one reading a second")
    # `timeout` inside the container, so no simulated board is left running.
    replay = subprocess.Popen(
        ["docker", "exec", "-i", "s4t-ditto-bridge", "timeout", str(n + 25), "python3",
         "s4t_mock_board.py", board, "--host", "crossbar", "--profile", "bearing",
         "--fast", "--hold", "6"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    head = []
    for line in replay.stdout:
        head.append(line)
        if "holding" in line:
            break
    else:
        check("the simulated board started", False, "".join(head)[-600:])
        return 1
    follow = subprocess.Popen(
        [sys.executable, "-u", str(HERE / "bearing_ml.py"), "demo", board, "--idle", "10"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    seen = []
    for line in follow.stdout:
        seen.append(line)
        print("     " + line.rstrip())
    replay.wait()
    out = "".join(head) + replay.stdout.read()
    stamps = [when(l.split()[1]) for l in out.splitlines()
              if l.startswith("[bearing] 2") and " left" in l]
    check("the board sent all %d readings" % n, len(stamps) == n, "%d sent" % len(stamps))
    check("the model missed none", not any("MISSED" in l for l in seen))
    position = {t: i for i, t in enumerate(stamps)}

    print("\n3. The audit log")
    api = "http://localhost:%s/audit/events?" % (env.get("AUDIT_API_EXTERNAL_PORT") or 8890)
    auth = {"Authorization": "Bearer " + env.get("AUDIT_API_TOKEN", "")}

    def events(action):
        """This board's records of one kind, all pages."""
        cursor, rows = 0, []
        while True:
            data = bm.http("GET", api + urllib.parse.urlencode(
                {"machine_id": board, "machine_action": action,
                 "from_seq": cursor, "limit": 10000}), headers=auth)[2]
            rows += data["items"]
            if not data.get("has_more"):
                return rows
            cursor = data["next_seq"]

    logged = {}
    for e in events("telemetry.report"):
        d = e["action"].get("detail") or {}
        if d.get("timestamp") and when(d["timestamp"]) in position:
            logged[position[when(d["timestamp"])]] = d.get("features")
    check("holds all %d readings" % n, len(logged) == n, "%d found" % len(logged))
    wrong = [i + 1 for i in logged if logged[i] != sent[i]]
    check("with exactly the 33 values of the CSV", logged and not wrong, "different: %s" % wrong)

    answered = {}
    for e in events("prediction.write"):
        p = (e["action"].get("detail") or {}).get("properties") or {}
        if e["actor"].get("type") == "service" and p.get("source_timestamp") \
                and when(p["source_timestamp"]) in position:
            answered[position[when(p["source_timestamp"])]] = p
    check("holds all %d predictions" % n, len(answered) == n, "%d found" % len(answered))
    for i, (label, score) in sorted(EXPECTED.items()):
        p = answered.get(i - 1) or {}
        got = p.get("late_life_probability")
        check("reading %d is %s, %.4f, as the model's author expects" % (i, label, score),
              p.get("prediction") == label and got is not None and abs(got - score) < 1e-9,
              "%s %s" % (p.get("prediction"), got))

    print("\n4. The twin")
    twin = bm.http("GET", status_url, headers=token)[2]
    check("reports the last reading",
          stamps and when((twin["reported"].get("timestamp") or "1970-01-01T00:00:00Z")) == stamps[-1]
          and twin["reported"].get("features") == sent[-1])
    check("holds the last prediction", twin.get("prediction") == answered.get(n - 1),
          twin.get("prediction"))

    print("\n5. Horizon's prediction history, asked from inside the Horizon container")
    r = docker("exec", "iotronic-ui", "python", "-c",
               "import urllib2; print(urllib2.urlopen('http://s4t-audit-logger:8891/board/"
               "%s/predictions?limit=%d', timeout=10).read())" % (board, n + 20))
    try:
        rows = json.loads(r.stdout)["rows"]
    except (ValueError, KeyError):
        rows = []
        check("answers", False, r.stdout[-400:])
    good = 0
    for row in rows:
        i = position.get(when(row["reading_time"])) if row.get("reading_time") else None
        good += (i is not None and row["prediction"] == answered.get(i)
                 and (row.get("telemetry") or {}).get("features") == sent[i])
    check("shows all %d predictions, each beside its own reading" % n, good == n, "%d correct" % good)

    print("\n%s" % ("EVERYTHING PASSED" if not FAILED else "%d CHECK(S) FAILED" % FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except bm.Failure as e:
        print("ERROR: %s" % e)
        sys.exit(1)
