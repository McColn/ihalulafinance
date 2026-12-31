from django.urls import path, re_path

from . import views

urlpatterns = [
    path("requests/", views.request_list, {"box": "all"}, name="request_list"),
    path("requests/inbox/", views.request_list, {"box": "inbox"}, name="request_inbox"),
    path("requests/mine/", views.request_list, {"box": "mine"}, name="request_mine"),
    path("requests/involved/", views.request_list, {"box": "involved"}, name="request_involved"),
    path("requests/receipts/", views.request_list, {"box": "receipts"}, name="request_receipts"),
    path("requests/new/", views.request_new, name="request_new"),
    path("requests/<int:pk>/", views.request_detail, name="request_detail"),
    path("requests/<int:pk>/code/", views.request_code, name="request_code"),
    path("requests/<int:pk>/payout/", views.request_payout, name="request_payout"),
    path("requests/<int:pk>/<str:action>/", views.request_act, name="request_act"),
    path("requests/files/<int:pk>/", views.step_attachment, name="step_attachment"),
    re_path(r"^webhooks/snippe/?$", views.snippe_webhook, name="snippe_webhook"),
    path("payments/", views.payment_queue, name="payment_queue"),
]
