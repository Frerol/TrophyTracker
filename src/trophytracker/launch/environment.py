"""Host environment handed to emulator and helper processes."""
from .. import child_process


def child_environment() -> dict[str, str]:
    """Return the host environment for external programs."""
    return child_process.child_environment()
