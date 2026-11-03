import hashlib

import pytest

from files.storage import CopyError, copy_into_place, get_staging_path

GOOD = b"payload"
GOOD_HASH = hashlib.sha256(GOOD).hexdigest()


def test_copy_creates_missing_folders_and_leaves_no_tmp(tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(GOOD)
    dest = tmp_path / "a" / "b" / "c" / "out.ma"
    copy_into_place(str(src), str(dest), GOOD_HASH)
    assert dest.read_bytes() == GOOD
    assert list(dest.parent.iterdir()) == [dest]


def test_copy_overwrites_an_existing_file(tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(GOOD)
    dest = tmp_path / "out.ma"
    dest.write_bytes(b"old")
    copy_into_place(str(src), str(dest), GOOD_HASH)
    assert dest.read_bytes() == GOOD


def test_hash_mismatch_raises_names_dest_and_cleans_up(tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(GOOD)
    dest = tmp_path / "x" / "out.ma"
    with pytest.raises(CopyError) as exc:
        copy_into_place(str(src), str(dest), "wrong")
    assert str(dest) in str(exc.value)
    assert not dest.exists() and not (tmp_path / "x" / "out.ma.tmp").exists()


def test_hash_mismatch_keeps_the_previous_file_intact(tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(GOOD)
    dest = tmp_path / "out.ma"
    dest.write_bytes(b"old")
    with pytest.raises(CopyError):
        copy_into_place(str(src), str(dest), "wrong")
    assert dest.read_bytes() == b"old"


def test_missing_source_error_names_dest(tmp_path):
    dest = tmp_path / "out.ma"
    with pytest.raises(CopyError) as exc:
        copy_into_place(str(tmp_path / "nope"), str(dest), GOOD_HASH)
    assert str(dest) in str(exc.value)
    assert not (tmp_path / "out.ma.tmp").exists()


def test_staging_root_is_read_dynamically(settings, tmp_path):
    settings.FILE_STAGING_ROOT = str(tmp_path / "one")
    first = get_staging_path("abcdef")
    settings.FILE_STAGING_ROOT = str(tmp_path / "two")
    assert get_staging_path("abcdef") != first


def test_concurrent_copies_to_one_dest_never_share_a_temp_name(tmp_path, monkeypatch):
    import hashlib
    import shutil

    import files.storage as storage

    src = tmp_path / "src.bin"
    src.write_bytes(b"x")
    digest = hashlib.sha256(b"x").hexdigest()
    dest = tmp_path / "a" / "out.ma"
    temp_names = []
    real = shutil.copy2

    def spy(s, d, *a, **k):
        temp_names.append(d)
        return real(s, d, *a, **k)

    monkeypatch.setattr(storage.shutil, "copy2", spy)
    storage.copy_into_place(str(src), str(dest), digest)
    storage.copy_into_place(str(src), str(dest), digest)
    assert len(set(temp_names)) == 2
    assert all(n.startswith(str(dest)) and n.endswith(".tmp") for n in temp_names)
    assert all(n != str(dest) + ".tmp" for n in temp_names)
    assert sorted(p.name for p in dest.parent.iterdir()) == ["out.ma"]  # none left over
