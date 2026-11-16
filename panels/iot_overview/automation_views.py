# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
"""Automated Actions page: rules, the approval queue and their history.

Every request is relayed to the conductor's /v1/automation-* API with the
operator's own Keystone token, so the conductor's policies decide what each
person may do; this module makes no decision of its own. Twin reads (the
property picker) go to s4t-twin-api the same way.

PYTHON 2.7 (Horizon).
"""

import json
import logging

from django.http import JsonResponse
from django.utils.translation import ugettext_lazy as _
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_http_methods
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

import requests

from iotronic_ui.iot.iot_overview import views as ov

LOG = logging.getLogger(__name__)

# Roles the conductor's default policy lets approve a run. Only used to
# show or hide buttons; the conductor checks again.
APPROVER_ROLES = set(["admin", "admin_iot_project", "manager_iot_project"])
HIGH_RISK_AUTO_ROLES = set(["admin", "admin_iot_project"])
# A rule test reads every watched twin; give it a little longer.
TEST_TIMEOUT = 20

try:
    STRING_TYPES = (basestring,)             # noqa: F821  Python 2.7
except NameError:                            # pragma: no cover
    STRING_TYPES = (str,)


def _error_text(data):
    """IoTronic wraps errors as {"error_message": "<json with faultstring>"}."""
    msg = data.get("error_message")
    if isinstance(msg, STRING_TYPES):
        try:
            inner = json.loads(msg)
            return inner.get("faultstring") or msg
        except ValueError:
            return msg
    return data.get("error") or data.get("text")


def iot_call(request, method, path, payload=None, params=None, timeout=None):
    token = ov.token_of(request)
    if not token:
        return ov.fail("no Keystone token in this session", 401)
    try:
        base = ov.iot_base(request)
    except Exception as exc:
        return ov.fail("the iot endpoint is not in the Keystone catalog: %s"
                       % exc, 502)
    try:
        r = requests.request(
            method, base + path, params=params,
            headers={"X-Auth-Token": token, "Accept": "application/json",
                     "Content-Type": "application/json"},
            data=json.dumps(payload) if payload is not None else None,
            timeout=timeout or ov.READ_TIMEOUT)
    except Exception as exc:
        LOG.warning("iot_automation: conductor unreachable: %s", exc)
        return ov.fail("conductor unreachable: %s" % exc, 502)
    if r.status_code == 204:
        return JsonResponse({"ok": True})
    data = ov.as_json(r)
    if r.status_code >= 400:
        data = {"ok": False, "error": _error_text(data) or
                "conductor answered %s" % r.status_code}
    return JsonResponse(data, status=r.status_code, safe=False)


PAGES = ("rules", "edit", "rule", "queue")
PANEL_SEGMENT = "/iot_automation/"


class AutomationView(TemplateView):
    """One template, four pages with their own address: the rule list,
    the create/edit form, one rule (its definition, then its run log) and
    the approval queue. `page` and `uuid` come from automation_urls.py."""
    # Resolves to iot_overview/templates/iot_overview/automation.html (see the
    # note on IndexView.template_name in views.py).
    template_name = 'iot/iot_overview/automation.html'
    page_title = _("Automated Actions")

    def get_context_data(self, **kwargs):
        context = super(AutomationView, self).get_context_data(**kwargs)
        context['page_title'] = self.page_title
        roles = ov.user_roles(self.request)
        path = self.request.path
        # the panel's own root, whatever Horizon's WEBROOT is: every page
        # and every JSON call is addressed from it
        base = (path.split(PANEL_SEGMENT)[0] + PANEL_SEGMENT
                if PANEL_SEGMENT in path else path)
        page = self.kwargs.get("page", "rules")
        context['config_json'] = ov.safe_script_json({
            "page": page if page in PAGES else "rules",
            "uuid": self.kwargs.get("uuid"),
            "base": base,
            "can_approve": bool(roles & APPROVER_ROLES),
            "can_auto_high_risk": bool(roles & HIGH_RISK_AUTO_ROLES),
            "user": getattr(self.request.user, "username", None),
        })
        return context


def _list(request, path, key):
    """(items, error) from a conductor list endpoint."""
    resp = iot_call(request, "GET", path, params={"limit": 500})
    try:
        data = json.loads(resp.content)
    except ValueError:
        return [], "unreadable answer from %s" % path
    if resp.status_code != 200:
        return [], data.get("error")
    return data.get(key) or [], None


@require_GET
def catalog(request):
    """What the rule form offers: machines, fleets, plugins, services."""
    payload, error = ov.fetch_boards()
    boards = []
    for b in ov.board_rows(payload, request):
        machine = (b.get("attributes") or {}).get("machine")
        boards.append({"uuid": b["uuid"], "name": b["name"],
                       "online": b["online"], "twin": b["twin"],
                       "fleet": b["fleet"], "type": b.get("type"),
                       "profile": machine.get("profile")
                       if isinstance(machine, dict) else None})
    plugins, plugin_error = _list(request, "/plugins", "plugins")
    fleets, fleet_error = _list(request, "/fleets", "fleets")
    services, service_error = _list(request, "/services", "services")
    return JsonResponse({
        "boards": boards, "boards_error": error,
        "plugins": [{"uuid": p.get("uuid"), "name": p.get("name"),
                     "public": p.get("public")} for p in plugins],
        "plugins_error": plugin_error,
        "fleets": [{"uuid": f.get("uuid"), "name": f.get("name")}
                   for f in fleets],
        "fleets_error": fleet_error,
        "services": [{"uuid": x.get("uuid"), "name": x.get("name"),
                      "port": x.get("port"), "protocol": x.get("protocol")}
                     for x in services],
        "services_error": service_error})


@require_GET
def twin(request, uuid):
    """Reported values and the allow list of one machine, for the form."""
    return ov.relay(request, "GET", "/twin/%s/status" % uuid)


@require_http_methods(["GET", "POST"])
def rules(request):
    if request.method == "GET":
        return iot_call(request, "GET", "/automation-rules",
                        params={"limit": 500})
    body = ov.body_json(request)
    if body is None:
        return ov.fail("body must be a JSON object", 400)
    return iot_call(request, "POST", "/automation-rules", body)


@require_http_methods(["GET", "PATCH", "DELETE"])
def rule(request, uuid):
    path = "/automation-rules/%s" % uuid
    if request.method == "PATCH":
        body = ov.body_json(request)
        if body is None:
            return ov.fail("body must be a JSON object", 400)
        return iot_call(request, "PATCH", path, body)
    return iot_call(request, request.method, path)


@require_POST
def rule_test(request, uuid):
    return iot_call(request, "POST", "/automation-rules/%s/test" % uuid, {},
                    timeout=TEST_TIMEOUT)


# Run-log filters passed through to the conductor, which validates them.
RUN_PARAMS = ("status", "kind", "board", "since", "q", "marker", "limit",
              "decided")


def _run_params(request, default_limit):
    params = {"limit": default_limit}
    for k in RUN_PARAMS:
        v = request.GET.get(k)
        if v:
            params[k] = v[:200]
    return params


@require_GET
def rule_runs(request, uuid):
    return iot_call(request, "GET", "/automation-rules/%s/runs" % uuid,
                    params=_run_params(request, 50))


@require_GET
def runs(request):
    return iot_call(request, "GET", "/automation-runs",
                    params=_run_params(request, 100))


@require_POST
def run_decide(request, uuid, decision):
    LOG.info("iot_automation: %s run %s by %s", decision, uuid,
             getattr(request.user, "username", "?"))
    return iot_call(request, "POST", "/automation-runs/%s/%s"
                    % (uuid, decision), {})
