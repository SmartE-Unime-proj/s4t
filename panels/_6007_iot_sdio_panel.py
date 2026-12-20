# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
#
# Adds "SDIO Federation" to the IoT dashboard. Mounted into
# /usr/share/openstack-dashboard/openstack_dashboard/enabled/ by
# docker-compose.sdio.yml. Self-contained: it does not need the Overview
# panel or the Ditto overlay. It sets no customization_module (Horizon has
# only one); sidebar position is handled by iot_overview/sidebar_order.py
# when that panel is installed, otherwise the entry is simply appended.

PANEL = 'iot_sdio'
PANEL_DASHBOARD = 'iot'
PANEL_GROUP = 'default'

ADD_PANEL = 'iotronic_ui.iot.iot_sdio.panel.IotSdio'
