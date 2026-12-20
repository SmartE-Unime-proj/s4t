# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.

from django.conf.urls import url

from iotronic_ui.iot.iot_sdio import views

CID = r'(?P<cid>ch-[0-9a-f]{12})'

# One page; every other route is a JSON endpoint on the same origin that the
# page calls, so the browser needs no credential besides the Horizon session.
urlpatterns = [
    url(r'^$', views.IndexView.as_view(), name='index'),
    url(r'^overview/$', views.overview, name='overview'),
    url(r'^channels/create/$', views.create_channel, name='create'),
    url(r'^channels/' + CID + r'/(?P<action>pause|resume|close)/$',
        views.channel_action, name='action'),
    url(r'^reshape/$', views.reshape, name='reshape'),
    url(r'^load/$', views.load, name='load'),
    url(r'^pending/$', views.process_pending, name='pending'),
]
