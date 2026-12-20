# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
"""Automated Actions page, in the IoT sidebar next to Overview.

Lives in the iot_overview package (already mounted into iotronic-ui) with
its own URL module, so the only new mount is the enabled file
_6006_iot_automation_panel.py. PYTHON 2.7.
"""

from django.utils.translation import ugettext_lazy as _

import horizon

from iotronic_ui.iot import dashboard


class IotAutomation(horizon.Panel):
    name = _("Automated Actions")
    slug = "iot_automation"
    # Relative to this package: iot_overview/automation_urls.py
    urls = "automation_urls"


dashboard.Iot.register(IotAutomation)
