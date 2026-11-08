from rest_framework.routers import DefaultRouter
from files.views import FileTypeViewSet, FileViewSet, AnnotationViewSet, LinkFileViewSet, StorageViewSet
from django.urls import path, include

router = DefaultRouter()
router.register("files", FileViewSet, basename="file")
router.register("filetypes", FileTypeViewSet, basename="filetype")
router.register("linkfiles", LinkFileViewSet, basename="linkfile")
router.register("storage", StorageViewSet, basename="storage")
router.register("annotations", AnnotationViewSet, basename="annotation")
urlpatterns = [path("", include(router.urls))]
