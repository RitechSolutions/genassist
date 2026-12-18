"""Reasons and messages for files an S3 Sync Now could not sync, and the S3 and transcription steps behind them."""

from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError, NoCredentialsError

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.modules.data.load_result import DocumentNotLoadedError
from app.modules.data.s3_sync_failures import (
    OutputFolderMoveError,
    failure_reason,
    failures_message,
)


def _s3_error(code, operation="GetObject"):
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def _wrapped(cause, message="Failed to process file"):
    error = Exception(message)
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    "error, reason",
    [
        (_wrapped(AppException(ErrorKey.ERROR_TIMEOUT_WHISPER_SERVICE)), "transcription took longer than 200 seconds"),
        (_wrapped(AppException(ErrorKey.ERROR_CONNECTING_WHISPER_SERVICE)), "the transcription service could not be reached"),
        (
            _wrapped(AppException(ErrorKey.ERROR_RETURN_WHISPER_SERVICE)),
            "the transcription service returned an error",
        ),
        (_wrapped(_s3_error("AccessDenied"), "S3 move failed"), "access denied by S3"),
        (_wrapped(_s3_error("403", "HeadObject")), "access denied by S3"),
        (_wrapped(_s3_error("NoSuchKey"), "S3 download failed"), "the file is no longer in the bucket"),
        (_s3_error("SlowDown"), "S3 refused the request (SlowDown)"),
        (NoCredentialsError(), "the server has no AWS access"),
        (DocumentNotLoadedError("a.txt has no readable text"), "a.txt has no readable text"),
        (OutputFolderMoveError("not moved to the output folder: access denied by S3"), "not moved to the output folder: access denied by S3"),
        (RuntimeError("socket closed"), "unexpected error (RuntimeError)"),
    ],
    ids=[
        "transcription timeout", "transcription unreachable", "unreadable audio", "S3 access denied", "S3 403 with no error name", "file gone",
        "other S3 code", "no AWS access", "not loaded", "not moved", "unknown error",
    ],
)
def test_failure_reason(error, reason):
    assert failure_reason(error) == reason


def test_name_given_to_a_moved_file_is_recognised_as_a_moved_copy():
    from app.tasks.kb_batch_tasks import MOVED_FILE_NAME, _moved_file_name

    name = _moved_file_name("docs/2026/report.pdf", datetime(2026, 12, 7, 13, 40, 34))

    assert name == "20261207134034_moved_report.pdf"
    assert MOVED_FILE_NAME.fullmatch(name)


def test_error_hidden_with_from_none_does_not_decide_the_reason():
    try:
        try:
            raise _s3_error("NoSuchKey")
        except ClientError:
            raise ValueError("bad header") from None
    except ValueError as error:
        assert failure_reason(error) == "unexpected error (ValueError)"


def test_unknown_error_inside_the_readers_wrapper_is_named_by_its_own_type():
    import zipfile

    assert failure_reason(_wrapped(zipfile.BadZipFile("File is not a zip file"))) == "unexpected error (BadZipFile)"


def test_unknown_wrapper_around_a_generic_transcription_error_falls_through_to_the_real_cause():
    generic = AppException(ErrorKey.INTERNAL_ERROR)
    generic.__context__ = _s3_error("AccessDenied")

    assert failure_reason(_wrapped(generic)) == "access denied by S3"


def test_timeout_reason_follows_the_setting():
    with patch("app.modules.data.s3_sync_failures.settings") as fake_settings:
        fake_settings.WHISPER_TIMEOUT_SECONDS = 600.0

        assert failure_reason(AppException(ErrorKey.ERROR_TIMEOUT_WHISPER_SERVICE)) == (
            "transcription took longer than 600 seconds"
        )


def test_message_names_up_to_five_files_and_counts_the_rest():
    failures = [(f"audio/{n}.mp3", "access denied by S3") for n in range(7)]

    message = failures_message(failures, files_tried=10)

    assert message.startswith("7 of 10 file(s) were not synced. audio/0.mp3: access denied by S3; ")
    assert "audio/4.mp3" in message and "audio/5.mp3" not in message
    assert message.endswith("; and 2 more.")


@pytest.mark.parametrize(
    "file_key, output_path, expected",
    [
        ("processed/20261207124216_moved_a.mp3", "processed/", True),
        ("processed/20261207124216_moved_a.mp3", "processed", True),
        ("audio/processed/20261207124216_moved_a.mp3", "audio/processed/", True),
        ("audio/20261207124216_moved_a.mp3", "audio/", True),
        ("audio/a.mp3", "audio/", False),
        ("audio/20261205093011_agent42.mp3", "audio/", False),
        ("audio/sub/20261207124216_moved_a.mp3", "audio/", False),
        ("processedold/20261207124216_moved_a.mp3", "processed/", False),
        ("audio/20261207124216_moved_a.mp3", None, False),
        ("audio/20261207124216_moved_a.mp3", "", False),
    ],
    ids=[
        "moved copy", "path without slash", "nested output folder", "output is the input folder",
        "original in the output folder", "recording named with a timestamp", "file in a subfolder",
        "similar folder name", "no output", "empty output",
    ],
)
def test_is_moved_output_file(file_key, output_path, expected):
    from app.tasks.kb_batch_tasks import _is_moved_output_file

    assert _is_moved_output_file(file_key, output_path) is expected


def _downloaded_file(name, content):
    file = BytesIO(content)
    file.name = file.filename = name
    file.length = len(content)
    file.last_modified = datetime(2026, 12, 1, tzinfo=timezone.utc)
    return file


@pytest.mark.asyncio
async def test_extract_mode_reads_the_downloaded_file():
    from app.tasks.kb_batch_tasks import get_content_from_file

    result = await get_content_from_file(mode="extract", file=_downloaded_file("hours.txt", b"Open 9 to 18."))

    assert "Open 9 to 18." in result["content"]


@pytest.mark.asyncio
async def test_none_mode_reads_the_file_as_text():
    from app.tasks.kb_batch_tasks import get_content_from_file

    result = await get_content_from_file(mode="none", file=_downloaded_file("hours.txt", b"Open 9 to 18."))

    assert result["content"] == "Open 9 to 18."


@pytest.mark.asyncio
async def test_transcription_error_keeps_its_cause_when_the_file_cannot_be_read():
    from app.tasks import kb_batch_tasks

    timeout = AppException(ErrorKey.ERROR_TIMEOUT_WHISPER_SERVICE)
    with patch.object(kb_batch_tasks, "transcribe_audio_whisper", AsyncMock(side_effect=timeout)):
        with pytest.raises(Exception) as raised:
            await kb_batch_tasks.get_content_from_file(mode="transcribe", file=_downloaded_file("a.mp3", b"\x00"))

    assert failure_reason(raised.value) == "transcription took longer than 200 seconds"


class _FakeS3:
    """A boto3 S3 client whose listing comes in pages and whose deletes can be refused."""

    def __init__(self, pages=(), refused_deletes=()):
        self.pages = pages
        self.refused_deletes = set(refused_deletes)
        self.copied = []
        self.deleted = []
        self.list_params = None

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        paginator = MagicMock()
        paginator.paginate.side_effect = self._paginate
        return paginator

    def _paginate(self, **params):
        self.list_params = params
        return iter(self.pages)

    def copy_object(self, Bucket, CopySource, Key):
        self.copied.append(Key)

    def delete_object(self, Bucket, Key):
        if Key in self.refused_deletes:
            raise _s3_error("AccessDenied", "DeleteObject")
        self.deleted.append(Key)


def _listed_object(key):
    return {"Key": key, "Size": 4, "LastModified": datetime(2026, 12, 1, tzinfo=timezone.utc), "ETag": '"e"'}


@pytest.mark.asyncio
async def test_listing_reads_every_page_and_applies_the_filter():
    from app.tasks import kb_batch_tasks

    first_page = {"Contents": [_listed_object(f"audio/{n}.mp3") for n in range(1000)]}
    second_page = {"Contents": [_listed_object("audio/last.mp3"), _listed_object("audio/notes.txt")]}
    fake_s3 = _FakeS3(pages=[first_page, second_page])
    with patch.object(kb_batch_tasks, "build_s3_client", return_value=fake_s3):
        result = await kb_batch_tasks.s3_list_source(
            api_key=None, api_secret=None, region="us-east-1", bucket_name="acme", prefix="/audio/", filter="*.mp3"
        )

    keys = [listed["key"] for listed in result["files"]]
    assert len(keys) == 1001
    assert keys[-1] == "audio/last.mp3"
    assert fake_s3.list_params == {"Bucket": "acme", "Prefix": "audio/"}


@pytest.mark.asyncio
async def test_empty_bucket_lists_no_files():
    from app.tasks import kb_batch_tasks

    with patch.object(kb_batch_tasks, "build_s3_client", return_value=_FakeS3(pages=[{"KeyCount": 0}])):
        result = await kb_batch_tasks.s3_list_source(None, None, "us-east-1", "acme")

    assert result == {"files": []}


@pytest.mark.asyncio
async def test_move_whose_source_cannot_be_deleted_removes_the_copy_and_reports_access_denied():
    from app.tasks import kb_batch_tasks

    fake_s3 = _FakeS3(refused_deletes={"audio/a.mp3"})
    with patch.object(kb_batch_tasks, "build_s3_client", return_value=fake_s3):
        with pytest.raises(Exception) as raised:
            await kb_batch_tasks.s3_move_file(None, None, "us-east-1", "acme", "audio/a.mp3", "processed/1_a.mp3")

    assert fake_s3.copied == ["processed/1_a.mp3"]
    assert fake_s3.deleted == ["processed/1_a.mp3"]
    assert failure_reason(raised.value) == "access denied by S3"


@pytest.mark.asyncio
async def test_move_moves_the_file():
    from app.tasks import kb_batch_tasks

    fake_s3 = _FakeS3()
    with patch.object(kb_batch_tasks, "build_s3_client", return_value=fake_s3):
        await kb_batch_tasks.s3_move_file(None, None, "us-east-1", "acme", "audio/a.mp3", "processed/1_a.mp3")

    assert fake_s3.copied == ["processed/1_a.mp3"]
    assert fake_s3.deleted == ["audio/a.mp3"]
