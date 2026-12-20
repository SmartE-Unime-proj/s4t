# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
"""URLs of the Automated Actions page. PYTHON 2.7."""

from django.conf.urls import url

from iotronic_ui.iot.iot_overview import automation_views as views

UUID = r'(?P<uuid>[0-9a-fA-F-]{36})'

urlpatterns = [
    # pages
    url(r'^$', views.AutomationView.as_view(), {'page': 'rules'},
        name='index'),
    url(r'^new/$', views.AutomationView.as_view(), {'page': 'edit'},
        name='new'),
    url(r'^queue/$', views.AutomationView.as_view(), {'page': 'queue'},
        name='queue'),
    url(r'^' + UUID + r'/$', views.AutomationView.as_view(),
        {'page': 'rule'}, name='detail'),
    url(r'^' + UUID + r'/edit/$', views.AutomationView.as_view(),
        {'page': 'edit'}, name='edit'),
    # JSON, same origin, relayed to the conductor with the operator's token.
    url(r'^api/catalog/$', views.catalog, name='catalog'),
    url(r'^api/twin/' + UUID + r'/$', views.twin, name='twin'),
    url(r'^api/rules/$', views.rules, name='rules'),
    url(r'^api/rules/' + UUID + r'/$', views.rule, name='rule'),
    url(r'^api/rules/' + UUID + r'/test/$', views.rule_test, name='test'),
    url(r'^api/rules/' + UUID + r'/runs/$', views.rule_runs, name='runs'),
    url(r'^api/runs/$', views.runs, name='run_list'),
    url(r'^api/runs/' + UUID + r'/(?P<decision>approve|reject)/$',
        views.run_decide, name='decide'),
]
