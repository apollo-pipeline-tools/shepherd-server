import uuid
import factory
from factory.django import DjangoModelFactory

from files.models import FileType, File
from productions.tests.factories import CutUnitFactory
from tasks.tests.factories import TaskFactory


class FileTypeFactory(DjangoModelFactory):
    class Meta:
        model = FileType

    name = factory.Sequence(lambda n: f"FileType {n}")
    extensions = ["ma"]
    package = False


class FileFactory(DjangoModelFactory):
    class Meta:
        model = File

    name = factory.Sequence(lambda n: f"file_{n}.ma")
    path = factory.Sequence(lambda n: f"/projects/APL/file_{n}.ma")
    storage_key = factory.LazyFunction(uuid.uuid4)
    size = 1024
    hash = factory.Sequence(lambda n: f"hash{n}")
    type = factory.SubFactory(FileTypeFactory)
    task = factory.SubFactory(TaskFactory, cut_unit=factory.SubFactory(CutUnitFactory))
    project = factory.SelfAttribute("task.cut_unit.project")
    role = "publish"
    storage_mode = "server"
    upload_status = "uploaded"
    save_status = "copy_successful"
