from typing import Optional

GOOGLE_DRIVE_SOURCE_TYPE = "google_drive"
GOOGLE_DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"


def is_google_drive_source(source_type: Optional[str]) -> bool:
    """True when the data source is a Google Drive connection."""
    return (source_type or "").lower() == GOOGLE_DRIVE_SOURCE_TYPE


def has_drive_file_access(granted_scope: Optional[str]) -> bool:
    """True when the scopes Google granted include per-file Drive access."""
    return GOOGLE_DRIVE_FILE_SCOPE in (granted_scope or "").split()
