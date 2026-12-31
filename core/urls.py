from django.urls import path

from . import approvals, views

urlpatterns = [
    path("", views.home, name="home"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("approvals/", approvals.approvals, name="approvals"),
    path("settings/company/", views.company_settings, name="company_settings"),
    path("settings/company/stamp.png", views.company_stamp, name="company_stamp"),
    path("notifications/", views.notifications, name="notifications"),
    path("notifications/<int:pk>/", views.notification_open, name="notification_open"),
    path("notifications/read-all/", views.notifications_read_all, name="notifications_read_all"),
    path("session/ping/", views.session_ping, name="session_ping"),
    path("language/", views.set_language, name="set_language"),
]
