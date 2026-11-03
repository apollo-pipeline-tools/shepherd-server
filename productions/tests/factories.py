import factory
from factory.django import DjangoModelFactory

from productions.models import Project, AssetType, CutUnit, Variation, Asset


class ProjectFactory(DjangoModelFactory):
    class Meta:
        model = Project

    name = factory.Sequence(lambda n: f"Project {n}")
    code = factory.Sequence(lambda n: f"project-{n}")
    production_type = "film"
    status = "open"
    root_dir = "/projects/test"


class AssetTypeFactory(DjangoModelFactory):
    class Meta:
        model = AssetType

    name = factory.Sequence(lambda n: f"AssetType {n}")
    short_name = factory.Sequence(lambda n: f"at{n}")


class CutUnitFactory(DjangoModelFactory):
    class Meta:
        model = CutUnit

    project = factory.SubFactory(ProjectFactory)
    name = factory.Sequence(lambda n: f"SH{n:04d}")
    type = "shot"
    start_frame = 1001
    end_frame = 1100


class AssetFactory(DjangoModelFactory):
    class Meta:
        model = Asset

    project = factory.SubFactory(ProjectFactory)
    name = factory.Sequence(lambda n: f"Asset{n}")
    type = factory.SubFactory(AssetTypeFactory)


class VariationFactory(DjangoModelFactory):
    class Meta:
        model = Variation

    head = factory.SubFactory(AssetFactory)
    name = "main"
