# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
"""SDIO Federation panel. PYTHON 2.7 (Horizon)."""

from django.utils.translation import ugettext_lazy as _

import horizon

from iotronic_ui.iot import dashboard


class IotSdio(horizon.Panel):
    name = _("SDIO Federation")
    slug = "iot_sdio"


dashboard.Iot.register(IotSdio)
