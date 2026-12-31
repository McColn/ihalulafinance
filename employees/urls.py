from django.urls import path

from . import views

urlpatterns = [
    path("employees/", views.employee_list, name="employee_list"),
    path("employees/export/", views.employee_export, name="employee_export"),
    path("employees/bulk-status/", views.employee_bulk_status, name="employee_bulk_status"),
    path("employees/<int:pk>/signature.png", views.signature_image, name="signature_image"),
    path("profile/signature/", views.my_signature, name="my_signature"),
    path("employees/add/", views.employee_add, name="employee_add"),
    path("employees/<int:pk>/", views.employee_detail, name="employee_detail"),
    path("employees/<int:pk>/edit/", views.employee_edit, name="employee_edit"),
    path("employees/<int:pk>/delete/", views.employee_delete, name="employee_delete"),
    path("employees/<int:pk>/status/", views.employee_toggle_status, name="employee_toggle_status"),
    path("employees/<int:pk>/password/", views.employee_set_password, name="employee_set_password"),

    path("employees/acting/", views.acting_list, name="acting_list"),
    path("employees/acting/add/", views.acting_add, name="acting_add"),
    path("employees/acting/<int:pk>/end/", views.acting_end, name="acting_end"),
    path("settings/ranks/", views.rank_list, name="rank_list"),
    path("settings/ranks/add/", views.rank_add, name="rank_add"),
    path("settings/ranks/standard/", views.rank_seed, name="rank_seed"),
    path("settings/ranks/<int:pk>/edit/", views.rank_edit, name="rank_edit"),
    path("settings/ranks/<int:pk>/delete/", views.rank_delete, name="rank_delete"),
    path("settings/departments/", views.department_list, name="department_list"),
    path("settings/departments/add/", views.department_add, name="department_add"),
    path("settings/departments/<int:pk>/edit/", views.department_edit, name="department_edit"),
    path("settings/departments/<int:pk>/delete/", views.department_delete, name="department_delete"),
]
