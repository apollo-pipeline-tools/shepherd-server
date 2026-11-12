import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient, APIRequestFactory

from core.permissions import ActionTierPermission, is_valid_tier
from productions.tests.factories import CutUnitFactory
from tasks.tests.factories import TaskFactory
from users.tests.factories import (
    AdminRoleFactory,
    ClientRoleFactory,
    RoleFactory,
    SupervisorRoleFactory,
    UserFactory,
)


@pytest.fixture
def api_client():
    return APIClient()


class FakeView:
    action = "do"
    action_tiers = {"do": "cap:assign_tasks"}


def allowed(user, tiers=None):
    view = FakeView()
    if tiers:
        view.action_tiers = tiers
    request = APIRequestFactory().post("/x/")
    request.user = user
    return ActionTierPermission().has_permission(request, view)


@pytest.mark.django_db
def test_staff_without_cap_denied():
    assert not allowed(UserFactory(role=RoleFactory()))


@pytest.mark.django_db
def test_staff_with_cap_allowed():
    assert allowed(UserFactory(role=RoleFactory(capabilities=["assign_tasks"])))


@pytest.mark.django_db
def test_supervisor_without_cap_allowed():
    assert allowed(UserFactory(role=SupervisorRoleFactory()))


@pytest.mark.django_db
def test_admin_allowed():
    assert allowed(UserFactory(role=AdminRoleFactory()))


@pytest.mark.django_db
def test_client_with_cap_denied():
    role = ClientRoleFactory(capabilities=["assign_tasks"])
    assert not allowed(UserFactory(role=role))


@pytest.mark.django_db
def test_user_with_no_role_denied():
    assert not allowed(UserFactory(role=None))


@pytest.mark.django_db
def test_unknown_cap_in_tier_denies_even_admin():
    tiers = {"do": "cap:nope"}
    assert not allowed(UserFactory(role=AdminRoleFactory()), tiers)


def test_is_valid_tier():
    assert is_valid_tier("cap:assign_tasks")
    assert is_valid_tier("staff")
    assert not is_valid_tier("cap:nope")
    assert not is_valid_tier("cap:")
    assert not is_valid_tier("bogus")


@pytest.mark.django_db
def test_role_rejects_unknown_capability():
    role = RoleFactory.build(capabilities=["assign_tasks", "fly"])
    with pytest.raises(ValidationError) as exc:
        role.full_clean(exclude=["name"])
    assert "capabilities" in exc.value.message_dict


@pytest.mark.django_db
def test_role_accepts_known_and_empty_capabilities():
    RoleFactory.build(capabilities=["assign_tasks"]).full_clean(exclude=["name"])
    RoleFactory.build().full_clean(exclude=["name"])


# --- TaskViewSet.assign / create ---


def _task_and_user(role):
    task = TaskFactory(cut_unit=CutUnitFactory())
    user = UserFactory(role=role)
    task.cut_unit.project.team.set([user])
    return task, user


@pytest.mark.django_db
def test_assign_staff_without_cap_403(api_client):
    task, user = _task_and_user(RoleFactory())
    api_client.force_authenticate(user=user)
    r = api_client.post(reverse("task-assign", args=[task.id]), {"add": [str(user.id)]})
    assert r.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_assign_staff_with_cap_200(api_client):
    task, user = _task_and_user(RoleFactory(capabilities=["assign_tasks"]))
    target = UserFactory()
    api_client.force_authenticate(user=user)
    r = api_client.post(reverse("task-assign", args=[task.id]), {"add": [str(target.id)]})
    assert r.status_code == status.HTTP_200_OK
    assert target in task.assignee.all()


@pytest.mark.django_db
def test_assign_self_with_cap_200(api_client):
    task, user = _task_and_user(RoleFactory(capabilities=["assign_tasks"]))
    api_client.force_authenticate(user=user)
    r = api_client.post(reverse("task-assign", args=[task.id]), {"add": [str(user.id)]})
    assert r.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_assign_supervisor_200(api_client):
    task, user = _task_and_user(SupervisorRoleFactory())
    target = UserFactory()
    api_client.force_authenticate(user=user)
    r = api_client.post(reverse("task-assign", args=[task.id]), {"add": [str(target.id)]})
    assert r.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_cap_does_not_grant_task_create(api_client):
    task, user = _task_and_user(RoleFactory(capabilities=["assign_tasks"]))
    api_client.force_authenticate(user=user)
    r = api_client.post(reverse("task-list"), {})
    assert r.status_code == status.HTTP_403_FORBIDDEN


# --- manage_team: admin-implied only, supervisors do not hold it ---

MANAGER_CAPS = ["manage_team"]


def _team_setup(role, in_team=True):
    from productions.tests.factories import ProjectFactory

    project = ProjectFactory()
    user = UserFactory(role=role)
    if in_team:
        project.team.add(user)
    return project, user


def _add(api_client, project, target):
    return api_client.post(reverse("project-team", args=[project.id]), {"user_id": str(target.id)})


def _remove(api_client, project, target):
    return api_client.delete(
        reverse("project-remove-team-member", kwargs={"pk": project.id, "user_id": target.id})
    )


def test_manage_team_not_implied_by_supervisor():
    from core.capabilities import implied_by

    assert implied_by("manage_team") == "admin"
    assert implied_by("assign_tasks") == "supervisor"


@pytest.mark.django_db
def test_supervisor_does_not_hold_manage_team():
    sup = UserFactory(role=SupervisorRoleFactory())
    assert not allowed(sup, {"do": "cap:manage_team"})


@pytest.mark.django_db
def test_supervisor_listing_manage_team_holds_it():
    sup = UserFactory(role=SupervisorRoleFactory(capabilities=MANAGER_CAPS))
    assert allowed(sup, {"do": "cap:manage_team"})


@pytest.mark.django_db
def test_admin_holds_manage_team_without_listing():
    assert allowed(UserFactory(role=AdminRoleFactory()), {"do": "cap:manage_team"})


@pytest.mark.django_db
def test_team_add_supervisor_403(api_client):
    project, user = _team_setup(SupervisorRoleFactory())
    target = UserFactory()
    api_client.force_authenticate(user=user)
    assert _add(api_client, project, target).status_code == status.HTTP_403_FORBIDDEN
    assert target not in project.team.all()


@pytest.mark.django_db
def test_team_remove_supervisor_403(api_client):
    project, user = _team_setup(SupervisorRoleFactory())
    member = UserFactory()
    project.team.add(member)
    api_client.force_authenticate(user=user)
    assert _remove(api_client, project, member).status_code == status.HTTP_403_FORBIDDEN
    assert member in project.team.all()


@pytest.mark.django_db
def test_team_add_holder_200(api_client):
    project, user = _team_setup(RoleFactory(capabilities=MANAGER_CAPS))
    target = UserFactory()
    api_client.force_authenticate(user=user)
    assert _add(api_client, project, target).status_code == status.HTTP_200_OK
    assert target in project.team.all()


@pytest.mark.django_db
def test_team_remove_holder_204(api_client):
    project, user = _team_setup(RoleFactory(capabilities=MANAGER_CAPS))
    member = UserFactory()
    project.team.add(member)
    api_client.force_authenticate(user=user)
    assert _remove(api_client, project, member).status_code == status.HTTP_204_NO_CONTENT
    assert member not in project.team.all()


@pytest.mark.django_db
def test_team_add_admin_200(api_client):
    project, user = _team_setup(AdminRoleFactory(), in_team=False)
    target = UserFactory()
    api_client.force_authenticate(user=user)
    assert _add(api_client, project, target).status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_team_add_and_remove_client_403(api_client):
    from productions.tests.factories import ProjectFactory

    project = ProjectFactory()
    client_user = UserFactory(role=ClientRoleFactory(capabilities=MANAGER_CAPS))
    project.clients.add(client_user)
    member = UserFactory()
    project.team.add(member)
    api_client.force_authenticate(user=client_user)
    assert _add(api_client, project, member).status_code == status.HTTP_403_FORBIDDEN
    assert _remove(api_client, project, member).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_team_holder_out_of_scope_project_404(api_client):
    project, user = _team_setup(RoleFactory(capabilities=MANAGER_CAPS), in_team=False)
    member = UserFactory()
    project.team.add(member)
    api_client.force_authenticate(user=user)
    assert _add(api_client, project, UserFactory()).status_code == status.HTTP_404_NOT_FOUND
    assert _remove(api_client, project, member).status_code == status.HTTP_404_NOT_FOUND
    assert member in project.team.all()


@pytest.mark.django_db
def test_team_get_still_staff(api_client):
    project, user = _team_setup(RoleFactory())
    api_client.force_authenticate(user=user)
    assert api_client.get(reverse("project-team", args=[project.id])).status_code == 200


# --- capabilities on /users/me/ ---


@pytest.mark.django_db
def test_me_lists_effective_capabilities(api_client):
    def caps(role):
        api_client.force_authenticate(user=UserFactory(role=role))
        return api_client.get(reverse("user-me")).json()["capabilities"]

    assert caps(RoleFactory()) == []
    assert caps(RoleFactory(capabilities=MANAGER_CAPS)) == ["manage_team"]
    assert caps(SupervisorRoleFactory()) == ["assign_tasks"]
    assert caps(AdminRoleFactory()) == ["assign_tasks", "manage_team"]


@pytest.mark.django_db
def test_capabilities_hidden_from_colleagues(api_client):
    other = UserFactory(role=RoleFactory(capabilities=MANAGER_CAPS))
    api_client.force_authenticate(user=UserFactory(role=SupervisorRoleFactory()))
    assert "capabilities" not in api_client.get(reverse("user-detail", args=[other.id])).json()
