from django.urls import path

from . import views

urlpatterns = [
    path("signin/", views.SignInView.as_view(), name="signin"),
    path("signin/verify/", views.signin_verify, name="signin_verify"),
    path("signout/", views.signout, name="signout"),
    path("profile/", views.profile, name="profile"),
    path("employees/<int:pk>/login-as/", views.login_as, name="login_as"),
    path("login-as/back/", views.login_as_stop, name="login_as_stop"),
    path("profile/password/", views.PasswordChangeView.as_view(), name="password_change"),
    path("forgot-password/", views.password_reset, name="password_reset"),
    path("forgot-password/code/", views.password_reset_verify, name="password_reset_done"),
    path("reset/<uidb64>/<token>/", views.PasswordResetConfirmView.as_view(), name="password_reset_confirm"),

    path("roles/", views.role_list, name="role_list"),
    path("roles/add/", views.role_add, name="role_add"),
    path("roles/<int:pk>/edit/", views.role_edit, name="role_edit"),
    path("roles/<int:pk>/delete/", views.role_delete, name="role_delete"),
]
