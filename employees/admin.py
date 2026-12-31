from django.contrib import admin

from .models import Department, Employee


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "head")
    search_fields = ("name", "code")


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("employee_no", "full_name", "email", "phone", "department", "is_active")
    list_filter = ("is_active", "department", "employment_type")
    search_fields = ("first_name", "last_name", "email", "phone", "employee_no")
    filter_horizontal = ("groups", "user_permissions")
    exclude = ("password",)
