from django.urls import path

from . import views

app_name = "facts"
urlpatterns = [
    path("", views.index, name="index"),
    path("source/<int:pk>/", views.source, name="source"),
    path("<int:pk>/", views.detail, name="detail"),
]
