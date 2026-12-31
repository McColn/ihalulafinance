from django.urls import path

from . import views

urlpatterns = [
    path("chat/", views.index, name="chat"),
    path("chat/<int:pk>/", views.index, name="chat_open"),
    path("chat/files/<int:pk>/", views.file, name="chat_file"),
    path("chat/api/unread/", views.unread, name="chat_unread"),
    path("chat/api/poll/", views.poll, name="chat_poll"),
    path("chat/api/direct/", views.direct, name="chat_direct"),
    path("chat/api/groups/", views.group_new, name="chat_group_new"),
    path("chat/api/messages/<int:pk>/delete/", views.delete, name="chat_delete"),
    path("chat/api/<int:pk>/", views.conversation, name="chat_conversation"),
    path("chat/api/<int:pk>/info/", views.info, name="chat_info"),
    path("chat/api/<int:pk>/send/", views.send, name="chat_send"),
    path("chat/api/<int:pk>/group/<str:action>/", views.group_act, name="chat_group_act"),
]
