from django.urls import path

from . import views

urlpatterns = [
    path("budget/", views.overview, name="budget_overview"),
    path("budget/items/save/", views.line_save, name="budget_line_save"),
    path("budget/items/<int:pk>/", views.line_detail, name="budget_line"),
    path("budget/items/<int:pk>/adjust/", views.line_adjust, name="budget_line_adjust"),
    path("budget/items/<int:pk>/delete/", views.line_delete, name="budget_line_delete"),
    path("budget/additions/", views.adjustments, name="budget_adjustments"),
    path("budget/periods/", views.periods, name="budget_periods"),
    path("budget/periods/<int:pk>/delete/", views.period_delete, name="budget_period_delete"),
]
