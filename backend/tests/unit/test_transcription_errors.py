"""Transcription errors: long recordings report timeouts, connection and reply errors like short ones."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunk_error, error_key",
    [
        (httpx.ReadTimeout("read timed out"), ErrorKey.ERROR_TIMEOUT_WHISPER_SERVICE),
        (httpx.ConnectError("refused"), ErrorKey.ERROR_CONNECTING_WHISPER_SERVICE),
        (httpx.ConnectTimeout("connect timed out"), ErrorKey.ERROR_CONNECTING_WHISPER_SERVICE),
    ],
    ids=["timeout", "unreachable", "connect timeout"],
)
async def test_long_recording_reports_the_transcription_error_like_a_short_one(chunk_error, error_key):
    from app.services import transcription

    with patch.object(transcription, "_save_source_to_temp", AsyncMock(return_value="/tmp/recording.mp3")), \
            patch.object(transcription, "_split_audio_to_chunks", return_value=["/tmp/c1.mp3", "/tmp/c2.mp3"]), \
            patch.object(transcription, "_transcribe_single_chunk", AsyncMock(side_effect=chunk_error)), \
            patch.object(transcription, "_cleanup_temp_files"):
        with pytest.raises(AppException) as raised:
            await transcription.transcribe_audio_whisper("/tmp/recording.mp3")

    assert raised.value.error_key == error_key


@pytest.mark.asyncio
async def test_long_recording_piece_with_an_unreadable_reply_is_named_like_a_short_one():
    from app.services import transcription

    reply = MagicMock()
    reply.raise_for_status = MagicMock()
    reply.json.side_effect = ValueError("not JSON")
    with patch.object(transcription, "_post_with_file", AsyncMock(return_value=reply)):
        with pytest.raises(AppException) as raised:
            await transcription._transcribe_single_chunk("/tmp/c1.mp3", {"model": "base.en"}, MagicMock())

    assert raised.value.error_key == ErrorKey.ERROR_RESPONSE_FORMAT


@pytest.mark.asyncio
async def test_short_recording_connect_timeout_is_reported_as_unreachable():
    from app.services import transcription

    with patch.object(transcription, "_post_with_file", AsyncMock(side_effect=httpx.ConnectTimeout("connect timed out"))):
        with pytest.raises(AppException) as raised:
            await transcription._transcribe_single_file("/tmp/recording.mp3", "base.en", None)

    assert raised.value.error_key == ErrorKey.ERROR_CONNECTING_WHISPER_SERVICE
