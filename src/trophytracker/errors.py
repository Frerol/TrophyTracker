"""Public exceptions with user-safe messages."""


class TrackerError(Exception):
    """Base for errors safe to present to the user."""


class ValidationError(TrackerError):
    pass


class ConflictError(TrackerError):
    pass


class NotFoundError(TrackerError):
    pass


class StorageError(TrackerError):
    pass


class SchemaError(StorageError):
    pass


class DatabaseDamageError(StorageError):
    """SQLite found damage, or recovery of a damaged database was interrupted."""


class Cancelled(TrackerError):
    pass


class BusyError(ConflictError):
    def __init__(self, running: str) -> None:
        self.running = running
        super().__init__(f"{running} is already running.")


class RequestError(TrackerError):
    pass


class AuthenticationError(RequestError):
    pass


class RateLimitError(RequestError):
    def __init__(self, message: str, retry_seconds: int = 0) -> None:
        super().__init__(message)
        self.retry_seconds = retry_seconds


class LaunchError(TrackerError):
    pass
