from django.urls import path

from . import views

app_name = "matching"
urlpatterns = [
    path("", views.index, name="index"),
    path("runs/<int:pk>/", views.report, name="report"),
    path("runs/<int:pk>/retry/", views.retry, name="retry"),
]
