from django.urls import path

from . import views

urlpatterns = [
    path("finance/cash-flow/", views.cash_flow, name="cash_flow"),
    path("finance/cash-flow/export/", views.cash_flow_export, name="cash_flow_export"),
    path("finance/expenses/", views.expense_list, name="expense_list"),
    path("finance/money-in/", views.income_list, name="income_list"),
    # A new money in opens on collecting with Snippe; money already received is the second tab.
    path("finance/money-in/new/", views.income_collect, name="income_collect"),
    path("finance/money-in/new/received/", views.income_add, name="income_add"),
    path("finance/money-in/collect/<int:pk>/", views.income_collection, name="income_collection"),
    path("finance/money-in/<int:pk>/edit/", views.income_edit, name="income_edit"),
    path("finance/money-in/<int:pk>/delete/", views.income_delete, name="income_delete"),
]
