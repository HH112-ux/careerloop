from django.urls import path

from . import final_views, views

app_name = "rewriting"
urlpatterns = [
    path("versions/", final_views.versions, name="versions"),
    path("versions/<int:pk>/", final_views.final, name="final"),
    path("versions/<int:pk>/pdf/<int:approval_id>/", final_views.download, name="download"),
    path("", views.index, name="index"),
    path("jobs/<int:pk>/", views.job_workbench, name="job"),
    path("runs/<int:pk>/", views.workbench, name="workbench"),
]
