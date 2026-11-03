import factory
from factory.django import DjangoModelFactory

from users.models import Department, Role, User


class RoleFactory(DjangoModelFactory):
    class Meta:
        model = Role

    name = factory.Sequence(lambda n: f"Role {n}")
    rank = 1
    is_supervisor = False
    is_admin = False


class SupervisorRoleFactory(RoleFactory):
    name = factory.Sequence(lambda n: f"Supervisor {n}")
    is_supervisor = True


class AdminRoleFactory(RoleFactory):
    name = factory.Sequence(lambda n: f"Admin {n}")
    is_admin = True

class ClientRoleFactory(RoleFactory):
    name = factory.Sequence(lambda n: f"Client {n}")
    is_client = True


class DepartmentFactory(DjangoModelFactory):
    class Meta:
        model = Department

    name = factory.Sequence(lambda n: f"Department {n}")
    short_name = factory.Sequence(lambda n: f"D {n}")
    color = "#000000"


class UserFactory(DjangoModelFactory):
    class Meta:
        model = User
        skip_postgeneration_save = True  # password hook saves explicitly

    username = factory.Sequence(lambda n: f"user{n}")
    email = factory.Sequence(lambda n: f"user{n}@studio.test")
    first_name = "Test"
    last_name = "User"
    role = None

    @factory.post_generation
    def password(self, create, extracted, **kwargs):
        raw = extracted or "testpass123"
        self.set_password(raw)
        if create:
            self.save()
