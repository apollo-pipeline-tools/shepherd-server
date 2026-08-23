from django.urls import path, include
from rest_framework.routers import DefaultRouter
from productions.views import (
    ProjectViewSet,
    CutUnitViewSet,
    AssetViewSet,
    VariationViewSet,
)

router = DefaultRouter()
router.register("projects", ProjectViewSet, basename="project")
router.register("cutunits", CutUnitViewSet, basename="cutunit")
router.register("assets", AssetViewSet, basename="asset")
router.register("variations", VariationViewSet, basename="variation")

urlpatterns = [path("", include(router.urls))]
