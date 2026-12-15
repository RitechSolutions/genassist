"""Version file copies and their removal, without a database server"""

import os
import shutil
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.services import ml_model_versions as versions_module
from app.services.ml_model_versions import remove_files_after_commit


@pytest.fixture
def folders(monkeypatch, tmp_path):
    local = tmp_path / "ml_models"
    local.mkdir()
    versions = tmp_path / "versions"
    monkeypatch.setattr(versions_module, "resolve_model_path", lambda path: str(local / os.path.basename(path)))
    monkeypatch.setattr(versions_module, "VERSION_FILES_DIR", str(versions))
    return local, versions


class TestCopyLocalFile:
    def test_copies_the_file_into_the_models_version_folder(self, folders):
        local, versions = folders
        (local / "synthetic.pkl").write_bytes(b"run")
        model_id = uuid4()

        copied = versions_module._copy_local_file(model_id, "synthetic.pkl")

        assert os.path.dirname(copied) == str(versions / str(model_id))
        assert open(copied, "rb").read() == b"run"

    def test_a_failed_copy_falls_back_and_leaves_no_partial_file(self, folders, monkeypatch):
        local, versions = folders
        (local / "synthetic.pkl").write_bytes(b"run")
        model_id = uuid4()

        def copy_then_fail(source, destination):
            open(destination, "wb").write(b"r")  # half written
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(shutil, "copyfile", copy_then_fail)

        assert versions_module._copy_local_file(model_id, "synthetic.pkl") is None
        assert os.listdir(versions / str(model_id)) == []

    def test_an_unwritable_folder_falls_back(self, folders, monkeypatch):
        local, _ = folders
        (local / "synthetic.pkl").write_bytes(b"run")

        def refuse(*_, **__):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(os, "makedirs", refuse)

        assert versions_module._copy_local_file(uuid4(), "synthetic.pkl") is None


@pytest.fixture
def session():
    with Session(create_engine("sqlite://")) as session:
        session.execute(text("SELECT 1"))  # start a real transaction
        yield session


def _version_files(versions, model_id, earlier):
    folder = versions / str(model_id)
    folder.mkdir(parents=True)
    (folder / "copy.pkl").write_bytes(b"v1")
    earlier.write_bytes(b"old")
    return folder


class TestRemoveFilesAfterCommit:
    def test_files_go_when_the_delete_commits(self, folders, session):
        local, versions = folders
        model_id, earlier = uuid4(), local / "earlier.pkl"
        folder = _version_files(versions, model_id, earlier)

        remove_files_after_commit(session, model_id, (str(earlier),))
        assert folder.exists() and earlier.exists()  # nothing removed before the commit
        session.commit()

        assert not folder.exists()
        assert not earlier.exists()

    def test_files_stay_when_the_delete_rolls_back(self, folders, session):
        local, versions = folders
        model_id, earlier = uuid4(), local / "earlier.pkl"
        folder = _version_files(versions, model_id, earlier)

        remove_files_after_commit(session, model_id, (str(earlier),))
        session.rollback()
        session.execute(text("SELECT 1"))
        session.commit()  # a later commit doesn't remove them either

        assert (folder / "copy.pkl").exists()
        assert earlier.exists()

    def test_a_savepoint_commit_does_not_remove_files(self, folders, session):
        _, versions = folders
        model_id = uuid4()
        folder = versions / str(model_id)
        folder.mkdir(parents=True)

        with session.begin_nested():
            remove_files_after_commit(session, model_id)
        assert folder.exists()
        session.commit()
        assert not folder.exists()

    def test_a_file_already_gone_is_skipped(self, folders, session):
        local, _ = folders
        remove_files_after_commit(session, paths=(str(local / "missing.pkl"),))
        session.commit()  # no error
