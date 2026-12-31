from django.urls import path

from . import views

urlpatterns = [
    path("reports/company/", views.company_report_view, name="company_report"),
    path("books/balance-sheet/", views.balance_sheet, name="balance_sheet"),
    path("books/income-statement/", views.income_statement, name="income_statement"),
    path("books/trial-balance/", views.trial_balance, name="trial_balance"),
    path("books/accounts/", views.account_list, name="account_list"),
    path("books/accounts/<int:pk>/", views.account_ledger, name="account_ledger"),
    path("books/accounts/<int:pk>/delete/", views.account_delete, name="account_delete"),
    path("books/journal/", views.journal_list, name="journal_list"),
    path("books/journal/new/", views.journal_new, name="journal_new"),
    path("books/journal/opening/", views.opening_balances, name="opening_balances"),
    path("books/journal/<int:pk>/", views.journal_detail, name="journal_detail"),
    path("books/journal/<int:pk>/reverse/", views.journal_reverse, name="journal_reverse"),
    path("books/journal/<int:pk>/delete/", views.journal_delete, name="journal_delete"),
]
