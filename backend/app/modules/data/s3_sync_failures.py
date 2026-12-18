"""Plain reasons for the files an S3 Sync Now could not sync, and the message that lists them."""

from typing import Iterator, List, Optional, Tuple

from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError

from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.modules.data.load_result import ERRORS_SHOWN, DocumentNotLoadedError, KnowledgeBaseUnavailableError

TRANSCRIPTION_REASONS = {
    ErrorKey.ERROR_CONNECTING_WHISPER_SERVICE: "the transcription service could not be reached",
    ErrorKey.ERROR_RETURN_WHISPER_SERVICE: "the transcription service returned an error",
    ErrorKey.ERROR_RESPONSE_FORMAT: "the transcription service sent an answer that could not be read",
}
S3_REASONS = {
    "AccessDenied": "access denied by S3",
    "403": "access denied by S3",
    "NoSuchKey": "the file is no longer in the bucket",
    "404": "the file is no longer in the bucket",
    "NoSuchBucket": "the bucket does not exist",
}
REASONS_AS_WRITTEN = (DocumentNotLoadedError, KnowledgeBaseUnavailableError)


class OutputFolderMoveError(Exception):
    """A file was loaded into the knowledge base but could not be moved to the output folder."""


def _raised_from(error: BaseException) -> Optional[BaseException]:
    """The error this one was raised from; none when the code hid it with `from None`."""
    if error.__cause__ is not None:
        return error.__cause__
    if error.__suppress_context__:
        return None
    return error.__context__


def _error_chain(error: BaseException) -> Iterator[BaseException]:
    """The error and the errors it was raised from, outermost first."""
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = _raised_from(current)


def _transcription_reason(error_key: ErrorKey) -> Optional[str]:
    if error_key == ErrorKey.ERROR_TIMEOUT_WHISPER_SERVICE:
        return f"transcription took longer than {settings.WHISPER_TIMEOUT_SECONDS:g} seconds"
    return TRANSCRIPTION_REASONS.get(error_key)


def _s3_reason(error: ClientError) -> str:
    code = str(error.response.get("Error", {}).get("Code", ""))
    return S3_REASONS.get(code, f"S3 refused the request ({code or 'unknown error'})")


def _reason_of(error: BaseException) -> Optional[str]:
    if isinstance(error, OutputFolderMoveError) or isinstance(error, REASONS_AS_WRITTEN):
        return str(error)
    if isinstance(error, AppException):
        return _transcription_reason(error.error_key)
    if isinstance(error, ClientError):
        return _s3_reason(error)
    if isinstance(error, NoCredentialsError):
        return "the server has no AWS access"
    if isinstance(error, EndpointConnectionError):
        return "S3 could not be reached"
    return None


def failure_reason(error: BaseException) -> str:
    """A reason a user can act on; the first known error in the chain decides it, else the innermost error's type."""
    chain = list(_error_chain(error))
    for link in chain:
        reason = _reason_of(link)
        if reason:
            return reason
    return f"unexpected error ({type(chain[-1]).__name__})"


def failures_message(failures: List[Tuple[str, str]], files_tried: int) -> str:
    """The sync's message naming the files that were not synced and why."""
    shown = "; ".join(f"{file_key}: {reason}" for file_key, reason in failures[:ERRORS_SHOWN])
    hidden_count = len(failures) - ERRORS_SHOWN
    more = f"; and {hidden_count} more" if hidden_count > 0 else ""
    return f"{len(failures)} of {files_tried} file(s) were not synced. {shown}{more}."
