#!/usr/bin/env python3
"""
test_provisioner_markers.py - the short ID (marker) rules of the provisioner.

MariaDB hands out the numbers (AUTO_INCREMENT on board_markers.tag_id); what
is tested here is everything around that, with no database and no Ditto:

1. What changes in board_markers   plan_markers
2. What the twin carries           marker_attribute, active_markers,
                                   board_attributes, new_twin_body
3. When a twin is rewritten        attributes_differ
4. A whole pass                    reconcile, against a fake Ditto

    python3 scripts/test_provisioner_markers.py
    python3 scripts/test_provisioner_markers.py -v
"""

import importlib.util
import pathlib
import sys
from types import SimpleNamespace

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("prov", HERE / "s4t_ditto_provisioner.py")
prov = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prov)

PASS = FAIL = 0
VERBOSE = "-v" in sys.argv
A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"
C = "cccccccc-0000-4000-8000-000000000003"


def check(label, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
        if VERBOSE:
            print(f"  ok    {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}\n          got  {got!r}\n          want {want!r}")


def row(u, tag, retired=None, ver=0):
    return {"board_uuid": u, "tag_id": tag, "family": "tag36h11",
            "binding_version": ver, "retired_at": retired}


# ---------------------------------------------------------------------------
print("1. what changes in board_markers")
check("a board with no row gets one",
      prov.plan_markers({A, B}, [row(A, 1)]), ([B], [], []))
check("a deleted board's row is retired, not removed",
      prov.plan_markers({A}, [row(A, 1), row(B, 2)]), ([], [B], []))
check("an already retired row is left alone",
      prov.plan_markers({A}, [row(A, 1), row(B, 2, retired="2026-12-01")]), ([], [], []))
check("a board that comes back gets its old number back",
      prov.plan_markers({A, B}, [row(A, 1), row(B, 2, retired="2026-12-01")]), ([], [], [B]))
check("nothing to do", prov.plan_markers({A}, [row(A, 1)]), ([], [], []))
check("new boards in a stable order",
      prov.plan_markers({C, A, B}, [])[0], [A, B, C])
check("the limit is the last tag36h11 code", prov.MARKER_MAX_TAG, 586)

# ---------------------------------------------------------------------------
print("2. what the twin carries")
check("the twin's marker", prov.marker_attribute(row(A, 7, ver=2)),
      {"family": "tag36h11", "tagId": 7, "bindingVersion": 2})
check("only active rows are bindings",
      prov.active_markers([row(A, 1), row(B, 2, retired="x")]),
      {A: {"family": "tag36h11", "tagId": 1, "bindingVersion": 0}})
board = {"uuid": A, "name": "cnc-mill-01"}
check("no marker data: no marker key, so the twin's marker is left alone",
      "marker" in prov.board_attributes(board, "edge", None), False)
check("marker data: the board's binding",
      prov.board_attributes(board, "edge", {A: {"tagId": 1}})["marker"], {"tagId": 1})
check("marker data without this board: null, which removes a stale marker",
      prov.board_attributes(board, "edge", {})["marker"], None)
check("a new twin never carries a null marker",
      "marker" in prov.new_twin_body(board, "p", "edge", {})["attributes"], False)
check("a new twin carries its tag",
      prov.new_twin_body(board, "p", "edge", {A: {"tagId": 4}})["attributes"]["marker"],
      {"tagId": 4})

# ---------------------------------------------------------------------------
print("3. when a twin is rewritten")
want = prov.board_attributes(board, "edge", {A: {"family": "tag36h11", "tagId": 1,
                                                 "bindingVersion": 0}})
have = dict(want)
check("same marker: no write", prov.attributes_differ(want, have), False)
check("different marker: write",
      prov.attributes_differ(want, dict(have, marker={"tagId": 9})), True)
check("twin missing its marker: write",
      prov.attributes_differ(want, {k: v for k, v in have.items() if k != "marker"}), True)
no_data = prov.board_attributes(board, "edge", None)
check("no marker data: a twin's marker never causes a write",
      prov.attributes_differ(no_data, dict(no_data, marker={"tagId": 5})), False)


# ---------------------------------------------------------------------------
class FakeDitto:
    def __init__(self, twins):
        self.twins = twins
        self.calls = []

    def list_twins(self, ns):
        return dict(self.twins)

    def put(self, path, body, headers=None):
        self.calls.append(("PUT", path, body))
        return 201, {}

    def patch(self, path, body, headers=None):
        self.calls.append(("PATCH", path, body))
        return 204, {}

    def delete(self, path):
        self.calls.append(("DELETE", path, None))
        return 204, {}


OPTS = SimpleNamespace(namespace="s4t", fleet=None, policy="p", tier="edge",
                       repair_policies=False, allow_delete=False)

print("4. a whole pass")
d = FakeDitto({})
prov.reconcile(d, [{"uuid": A, "name": "m1"}], OPTS,
               {A: {"family": "tag36h11", "tagId": 3, "bindingVersion": 0}})
check("a new twin is created with its tag",
      d.calls[0][2]["attributes"]["marker"]["tagId"], 3)

current = prov.board_attributes({"uuid": A, "name": "m1"}, "edge", None)
d = FakeDitto({"s4t:" + A: {"thingId": "s4t:" + A, "attributes": current}})
prov.reconcile(d, [{"uuid": A, "name": "m1"}], OPTS,
               {A: {"family": "tag36h11", "tagId": 3, "bindingVersion": 0}})
check("an existing twin gets its tag added",
      [(m, b.get("marker")) for m, _, b in d.calls], [("PATCH", {"family": "tag36h11",
                                                                "tagId": 3,
                                                                "bindingVersion": 0})])

d = FakeDitto({"s4t:" + A: {"thingId": "s4t:" + A, "attributes": current}})
prov.reconcile(d, [{"uuid": A, "name": "m1"}], OPTS, None)
check("without the table, an untagged twin is not touched", d.calls, [])

gone = dict(current, marker={"family": "tag36h11", "tagId": 5, "bindingVersion": 0})
d = FakeDitto({"s4t:" + B: {"thingId": "s4t:" + B, "attributes": gone}})
prov.reconcile(d, [], OPTS, {})
check("a twin whose board is gone loses its tag and is marked orphaned",
      [(m, sorted(b)) for m, _, b in d.calls],
      [("PATCH", ["marker"]), ("PATCH", ["orphaned", "orphanedAt"])])
check("the tag is removed with a null", d.calls[0][2], {"marker": None})

d = FakeDitto({"s4t:" + B: {"thingId": "s4t:" + B, "attributes": gone}})
prov.reconcile(d, [], OPTS, None)
check("without the table, an orphan keeps its tag (only orphaned is set)",
      [sorted(b) for _, _, b in d.calls], [["orphaned", "orphanedAt"]])

fleet_opts = SimpleNamespace(**dict(vars(OPTS), fleet="line-1"))
d = FakeDitto({"s4t:" + B: {"thingId": "s4t:" + B, "attributes": gone}})
prov.reconcile(d, [{"uuid": B, "name": "m2", "fleet": "line-2"}], fleet_opts, {B: gone["marker"]})
check("a board outside --fleet keeps its tag",
      any(b == {"marker": None} for _, _, b in d.calls), False)

print(f"\n  {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
