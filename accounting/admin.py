from django.contrib import admin

from .models import Account, JournalEntry, JournalLine


class LineInline(admin.TabularInline):
    model = JournalLine
    extra = 0


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "type", "section", "key", "is_active")
    list_filter = ("type", "section", "is_active")


@admin.register(JournalEntry)
class JournalEntryAdmin(admin.ModelAdmin):
    list_display = ("date", "description", "kind", "reference")
    inlines = [LineInline]
