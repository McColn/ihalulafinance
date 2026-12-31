from django.contrib import admin

from .models import AccessRequest, Document, Folder


@admin.register(Folder)
class FolderAdmin(admin.ModelAdmin):
    list_display = ("name", "parent", "created_by", "created_at")


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("title", "folder", "uploaded_by", "confidentiality", "created_at")
    list_filter = ("confidentiality",)


@admin.register(AccessRequest)
class AccessRequestAdmin(admin.ModelAdmin):
    list_display = ("requester", "document", "folder", "wants", "status", "created_at")
    list_filter = ("status",)
