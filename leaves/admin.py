from django.contrib import admin

from .models import LeaveAdjustment, LeaveFlowStep, LeaveRequest, LeaveStep, LeaveType, PublicHoliday


@admin.register(LeaveType)
class LeaveTypeAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "days_per_year", "count", "paid", "needs_certificate", "is_active"]


@admin.register(LeaveRequest)
class LeaveRequestAdmin(admin.ModelAdmin):
    list_display = ["employee", "leave_type", "start_date", "end_date", "days", "status", "certificate_status"]
    list_filter = ["status", "leave_type"]


for m in (LeaveFlowStep, PublicHoliday, LeaveStep, LeaveAdjustment):
    admin.site.register(m)
