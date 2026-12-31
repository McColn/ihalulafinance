from django.urls import path

from . import views

urlpatterns = [
    # library and its top tabs
    path("documents/", views.library, name="library"),
    path("documents/with-access/", views.library, {"tab": "access"}, name="library_access"),
    path("documents/no-access/", views.library, {"tab": "locked"}, name="library_locked"),
    path("documents/folders/<int:pk>/", views.folder_detail, name="library_folder"),
    path("documents/my-files/", views.library, {"tab": "mine"}, name="my_files"),
    path("documents/upload/", views.upload, name="doc_upload"),
    # folders (managers)
    path("documents/folders/new/", views.folder_add, name="folder_add"),
    path("documents/folders/<int:pk>/edit/", views.folder_edit, name="folder_edit"),
    path("documents/folders/<int:pk>/delete/", views.folder_delete, name="folder_delete"),
    path("documents/folders/<int:pk>/share/", views.folder_share, name="folder_share"),
    path("documents/folders/standard/", views.folder_seed, name="folder_seed"),
    # files
    path("documents/<int:pk>/", views.document_detail, name="document_detail"),
    path("documents/<int:pk>/view/", views.document_view, name="document_view"),
    path("documents/<int:pk>/page/<int:n>/", views.document_page, name="document_page"),
    path("documents/<int:pk>/file/", views.document_file, name="document_file"),
    path("documents/<int:pk>/move/", views.document_move, name="document_move"),
    path("documents/<int:pk>/delete/", views.document_delete, name="document_delete"),
    path("documents/<int:pk>/request/", views.access_new, name="access_new"),
    path("documents/<int:pk>/share/", views.document_share, name="document_share"),
    # access requests and granted access
    path("documents/access/", views.access_list, name="access_list"),
    path("documents/access/<int:pk>/", views.access_detail, name="access_detail"),
    path("documents/access/<int:pk>/<str:action>/", views.access_act, name="access_act"),
    path("documents/granted/", views.granted_list, name="granted_list"),
    path("documents/granted/<int:pk>/revoke/", views.grant_revoke, name="grant_revoke"),
]
