from django.urls import path, include
from rest_framework.routers import DefaultRouter
from users.views import (
    CustomTokenObtainPairView,
    CustomTokenRefreshView,
    LogoutView,
    UserViewSet,
    HandoffViewSet,
    HandoffExchangeView,
)

router = DefaultRouter()
router.register("users", UserViewSet, basename="user")

urlpatterns = [
    path("auth/token/", CustomTokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("auth/token/refresh/", CustomTokenRefreshView.as_view(), name="token_refresh"),
    path("auth/logout/", LogoutView.as_view({"post": "create"}), name="logout"),
    path("auth/handoff/", HandoffViewSet.as_view({"post": "create"}), name="handoff"),
    path(
        "auth/handoff/exchange/",
        HandoffExchangeView.as_view(),
        name="handoff_exchange",
    ),
    path("", include(router.urls)),
]
