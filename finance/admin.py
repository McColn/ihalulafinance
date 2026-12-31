from django.contrib import admin

from .models import Expense, Income


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    list_display = ["date", "title", "category", "source", "payee", "amount"]
    list_filter = ["category", "source"]
    search_fields = ["title", "payee"]


@admin.register(Income)
class IncomeAdmin(admin.ModelAdmin):
    list_display = ["date", "title", "category", "received_from", "method", "amount"]
    list_filter = ["category", "method"]
    search_fields = ["title", "received_from", "reference"]
