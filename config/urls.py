from django.contrib.auth import views as auth
from django.contrib.auth.decorators import login_not_required
from django.urls import include, path
from django.views.static import serve
from django.conf import settings

from workspace import views
from workspace.discovery.views import discover

urlpatterns = [
    path("", include("product.urls")),
    path("retention/", include("retention.urls")),
    path("match/", include("matching.urls")),
    path("rewrite/", include("rewriting.urls")),
    path("facts/", include("facts.urls")),
    path("login/", views.StyledLoginView.as_view(template_name="account.html", redirect_authenticated_user=True), name="login"),
    path("register/", views.register, name="register"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("settings/", views.model_settings, name="settings"),
    path("settings/models/", views.model_catalog, name="model_catalog"),
    path("resumes/", views.records, {"kind": "resume"}, name="resumes"),
    path("discover/", discover, name="discover"),
    path("jobs/", views.records, {"kind": "job"}, name="jobs"),
    path("resumes/<int:pk>/original/", views.original, name="original"),
    path("jobs/<int:pk>/delete/", views.delete_job, name="delete_job"),
    path("static/<path:path>", login_not_required(serve), {"document_root": settings.BASE_DIR / "static"}),
]
for kind in ("resume", "job"):
    prefix = f"{kind}s/"
    kwargs = {"kind": kind}
    urlpatterns += [
        path(prefix + "new/", views.editor, kwargs, name=f"new_{kind}"),
        path(prefix + "<int:pk>/", views.detail, kwargs, name=kind),
        path(prefix + "<int:pk>/edit/", views.editor, kwargs, name=f"edit_{kind}"),
        path(prefix + "<int:pk>/versions/<int:number>/", views.detail, kwargs, name=f"{kind}_version"),
    ]
