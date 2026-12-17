# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
"""SDIO Federation tab.

Every call is relayed, server side, to s4t-sdio-gateway with the operator's
own Keystone token. The gateway validates it, applies SDIO_WRITE_ROLES, talks
to the federator and writes the audit record, so this module makes no
decision of its own beyond hiding buttons a reader cannot use.

Self-contained on purpose (it does not import iot_overview), so the tab works
with or without the Ditto overlay. PYTHON 2.7.
"""

import json
import logging
import os

from django.http import JsonResponse
from django.utils.translation import ugettext_lazy as _
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

import requests

LOG = logging.getLogger(__name__)

# Overrides only: the defaults are right inside this stack, and Apache may
# start Horizon with a cleared environment (see the Overview panel's note).
GATEWAY = os.environ.get("S4T_SDIO_GATEWAY_URL", "http://s4t-sdio-gateway:8893")
TIMEOUT = float(os.environ.get("S4T_SDIO_TIMEOUT", "15"))
WRITE_ROLES = set(r.strip() for r in os.environ.get(
    "S4T_SDIO_WRITE_ROLES", "admin").split(",") if r.strip())
PANEL_SEGMENT = "/iot_sdio/"


def token_of(request):
    try:
        return request.user.token.id
    except Exception:
        return None


def user_roles(request):
    try:
        return set(r.get("name") for r in (request.user.roles or [])
                   if r.get("name"))
    except Exception:
        return set()


def safe_script_json(obj):
    """JSON for a <script> block: no value can close the block early."""
    return (json.dumps(obj).replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("&", "\\u0026"))


def fail(message, status):
    return JsonResponse({"ok": False, "error": message}, status=status)


def body_json(request):
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def relay(request, method, path, payload=None):
    token = token_of(request)
    if not token:
        return fail("no Keystone token in this session", 401)
    try:
        r = requests.request(
            method, GATEWAY.rstrip("/") + path,
            headers={"X-Auth-Token": token, "Content-Type": "application/json"},
            data=json.dumps(payload) if payload is not None else None,
            timeout=TIMEOUT)
    except Exception as exc:
        LOG.warning("iot_sdio: gateway unreachable: %s", exc)
        return fail("the SDIO gateway (s4t-sdio-gateway) is unreachable", 502)
    try:
        data = r.json()
    except ValueError:
        data = {"error": "unreadable answer from the gateway (HTTP %s)"
                % r.status_code}
    return JsonResponse(data, status=r.status_code, safe=False)


class IndexView(TemplateView):
    # THREE parts: <dashboard>/<panel>/<file>, as for the Overview panel.
    template_name = 'iot/iot_sdio/index.html'
    page_title = _("SDIO Federation")

    def get_context_data(self, **kwargs):
        context = super(IndexView, self).get_context_data(**kwargs)
        context['page_title'] = self.page_title
        path = self.request.path
        base = (path.split(PANEL_SEGMENT)[0] + PANEL_SEGMENT
                if PANEL_SEGMENT in path else path)
        context['config_json'] = safe_script_json({
            "base": base,
            "can_write": bool(user_roles(self.request) & WRITE_ROLES),
            "user": getattr(self.request.user, "username", None),
        })
        return context


@require_GET
def overview(request):
    return relay(request, "GET", "/sdio/overview")


@require_POST
def create_channel(request):
    req = body_json(request)
    if req is None:
        return fail("the body must be a JSON object", 400)
    return relay(request, "POST", "/sdio/channels", req)


@require_POST
def channel_action(request, cid, action):
    return relay(request, "POST", "/sdio/channels/%s/%s" % (cid, action), {})


@require_POST
def reshape(request):
    req = body_json(request)
    if req is None:
        return fail("the body must be a JSON object", 400)
    return relay(request, "POST", "/sdio/reshape", req)


@require_POST
def load(request):
    req = body_json(request)
    if req is None:
        return fail("the body must be a JSON object", 400)
    return relay(request, "POST", "/sdio/load", req)


@require_POST
def process_pending(request):
    req = body_json(request) or {}
    return relay(request, "POST", "/sdio/process-pending", req)
