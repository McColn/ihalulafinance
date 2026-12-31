from django.urls import path

from . import payment_views, views

urlpatterns = [
    path("payroll/", views.payroll_list, name="payroll_list"),
    path("payroll/new/", views.payroll_new, name="payroll_new"),
    path("payroll/<int:pk>/", views.payroll_detail, name="payroll_detail"),
    path("approvals/payroll/", views.approvals, name="payroll_approvals"),
    path("payroll/<int:pk>/approve/", views.payroll_approve, name="payroll_approve"),
    path("payroll/<int:pk>/cancel/", views.payroll_cancel, name="payroll_cancel"),
    path("payroll/<int:pk>/delete/", views.payroll_delete, name="payroll_delete"),
    path("payroll/<int:pk>/payslips.pdf", views.payroll_payslips_pdf, name="payroll_payslips_pdf"),
    path("payments/payroll/<int:pk>/", payment_views.payroll_payment, name="payroll_payment"),
    path("payments/payroll/<int:pk>/sending/", payment_views.payroll_payment_sending, name="payroll_payment_sending"),
    path("approvals/payments/", payment_views.payment_approvals, name="payment_approvals"),
    path("approvals/payments/<int:pk>/return/", payment_views.payroll_payment_return, name="payroll_payment_return"),
    path("approvals/payments/code/", payment_views.payment_token, name="payment_token"),
    path("approvals/payments/confirm/<int:token>/", payment_views.payment_confirm, name="payment_confirm"),
    path("my-payslips/", views.my_payslips, name="my_payslips"),
    path("payslips/<int:pk>.pdf", views.payslip_pdf, name="payslip_pdf"),
]
