from django.urls import path

from . import views

app_name = "rewriting"
urlpatterns = [
    path("", views.index, name="index"),
    path("jobs/<int:pk>/", views.job_workbench, name="job"),
    path("runs/<int:pk>/", views.workbench, name="workbench"),
]
