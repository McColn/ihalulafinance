from django.contrib import admin

from .models import Asset, AssetCategory, AssetEvent, Maintenance


@admin.register(AssetCategory)
class AssetCategoryAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "useful_life_years"]


@admin.register(Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display = ["tag", "name", "category", "status", "assigned_to", "purchase_cost"]
    list_filter = ["category", "status", "condition"]
    search_fields = ["tag", "name", "serial_number"]


admin.site.register(Maintenance)
admin.site.register(AssetEvent)
