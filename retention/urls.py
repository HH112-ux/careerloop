from django.urls import path, register_converter

from . import views


class Kind:
    regex = "resume|fact|draft"
    to_python = staticmethod(str)
    to_url = staticmethod(str)


register_converter(Kind, "material")
app_name = "retention"
base = "<material:kind>/<int:pk>/"
urlpatterns = [
    path("", views.overview, name="overview"),
    path(base, views.detail, name="detail"),
    path(base + "impact/", views.impact, name="impact"),
    path(base + "renew/", views.renew, name="renew"),
    path(base + "delete/", views.delete, name="delete"),
    path(base + "status/", views.status, name="status"),
    path("account/", views.account, name="account"),
    path("account/impact/", views.impact, name="account_impact"),
    path("account/close/", views.delete, name="close"),
    path("<path:unknown>", views.unknown),
]
