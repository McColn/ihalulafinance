from django.urls import path

from . import views

urlpatterns = [
    path("assets/", views.asset_list, name="asset_list"),
    path("assets/mine/", views.my_assets, name="my_assets"),
    path("assets/new/", views.asset_add, name="asset_add"),
    path("assets/maintenance/", views.maintenance_list, name="maintenance_list"),
    path("assets/categories/", views.asset_categories, name="asset_categories"),
    path("assets/categories/<int:pk>/delete/", views.asset_category_delete, name="asset_category_delete"),
    path("assets/<int:pk>/", views.asset_detail, name="asset_detail"),
    path("assets/<int:pk>/edit/", views.asset_edit, name="asset_edit"),
    path("assets/<int:pk>/delete/", views.asset_delete, name="asset_delete"),
    path("assets/<int:pk>/<str:action>/", views.asset_act, name="asset_act"),
]
