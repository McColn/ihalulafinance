from django.contrib import admin

from .models import Payroll, PayrollEntry


class EntryInline(admin.TabularInline):
    model = PayrollEntry
    extra = 0
    fields = ["full_name", "gross", "total_deductions", "net", "employer_total"]
    readonly_fields = fields
    can_delete = False


@admin.register(Payroll)
class PayrollAdmin(admin.ModelAdmin):
    list_display = ["label", "employee_count", "total_gross", "total_net", "total_cost", "created_at"]
    inlines = [EntryInline]
