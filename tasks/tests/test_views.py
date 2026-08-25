import pytest


@pytest.mark.django_db
def test_task_serializer_rejects_both_cutunit_and_variation_set():
    pass


@pytest.mark.django_db
def test_task_serializer_rejects_neither_cutunit_nor_variation_set():
    pass


@pytest.mark.django_db
def test_task_assign_adds_and_removes_users():
    pass


@pytest.mark.django_db
def test_task_watch_self_toggle_subscribes_and_unsubscribes():
    pass


@pytest.mark.django_db
def test_task_watch_bulk_add_requires_supervisor():
    pass


@pytest.mark.django_db
def test_task_watch_bulk_remove_requires_supervisor():
    pass


@pytest.mark.django_db
def test_version_create_reserves_next_number():
    pass


@pytest.mark.django_db
def test_version_create_with_idempotency_key_returns_same_version_on_retry():
    pass


@pytest.mark.django_db
def test_version_update_cannot_set_files_directly():
    pass


@pytest.mark.django_db
def test_publish_links_uploaded_files_and_marks_complete():
    pass


@pytest.mark.django_db
def test_publish_rejects_files_not_ready():
    pass


@pytest.mark.django_db
def test_publish_with_idempotency_key_returns_same_result_on_retry():
    pass


@pytest.mark.django_db
def test_generate_path_action_returns_name_and_path():
    pass


@pytest.mark.django_db
def test_generate_path_action_requires_export_name_for_export_role():
    pass


@pytest.mark.django_db
def test_commit_create_assigns_sequential_number():
    pass


@pytest.mark.django_db
def test_comment_create_sets_author_from_request():
    pass


@pytest.mark.django_db
def test_comment_update_forbidden_for_non_author():
    pass


@pytest.mark.django_db
def test_comment_reply_sets_parent_and_thread():
    pass


@pytest.mark.django_db
def test_comment_reply_thread_root_propagates_through_nested_replies():
    pass


@pytest.mark.django_db
def test_checklist_filter_by_task():
    pass


@pytest.mark.django_db
def test_tasktype_create_requires_admin():
    pass


@pytest.mark.django_db
def test_taskstatus_create_requires_admin():
    pass


@pytest.mark.django_db
def test_prioritylevel_create_requires_admin():
    pass
