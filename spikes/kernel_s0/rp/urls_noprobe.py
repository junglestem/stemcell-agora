from .urls import urlpatterns as _all

urlpatterns = [p for p in _all if "_spike" not in str(p.pattern)]
