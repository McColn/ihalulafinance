from django.urls import path

from . import views

urlpatterns = [
    path("leaves/", views.my_leaves, name="my_leaves"),
    path("leaves/apply/", views.leave_apply, name="leave_apply"),
    path("leaves/record/", views.leave_record, name="leave_record"),
    path("leaves/approvals/", views.leave_approvals, name="leave_approvals"),
    path("leaves/calendar/", views.leave_calendar, name="leave_calendar"),
    path("leaves/all/", views.leave_list, name="leave_list"),
    path("leaves/balances/", views.leave_balances, name="leave_balances"),
    path("leaves/certificates/", views.leave_certificates, name="leave_certificates"),
    path("leaves/settings/", views.leave_settings, name="leave_settings"),
    path("leaves/settings/<str:kind>/<int:pk>/delete/", views.leave_settings_delete, name="leave_settings_delete"),
    path("leaves/settings/flow/<int:pk>/<str:direction>/", views.leave_flow_move, name="leave_flow_move"),
    path("leaves/<int:pk>/", views.leave_detail, name="leave_detail"),
    path("leaves/<int:pk>/form.pdf", views.leave_form_pdf, name="leave_form_pdf"),
    path("leaves/<int:pk>/file/<str:kind>/", views.leave_file, name="leave_file"),
    path("leaves/<int:pk>/<str:action>/", views.leave_act, name="leave_act"),
]
