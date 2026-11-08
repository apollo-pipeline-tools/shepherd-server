import pytest


@pytest.fixture(autouse=True)
def _server_storage_root(settings, tmp_path):
    """Project folders live under tmp_path for every test (never the real /data/projects)."""
    settings.SERVER_STORAGE_ROOT = str(tmp_path)
