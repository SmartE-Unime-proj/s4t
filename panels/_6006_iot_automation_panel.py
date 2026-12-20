# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
#
# Adds "Automated Actions" to the IoT dashboard. Mounted into
# /usr/share/openstack-dashboard/openstack_dashboard/enabled/ by
# docker-compose.ditto.yml. Its position in the sidebar (right after
# Overview) is set by iot_overview/sidebar_order.py.

PANEL = 'iot_automation'
PANEL_DASHBOARD = 'iot'
PANEL_GROUP = 'default'

ADD_PANEL = 'iotronic_ui.iot.iot_overview.automation_panel.IotAutomation'
