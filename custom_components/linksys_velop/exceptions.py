"""Exceptions."""

from homeassistant.exceptions import HomeAssistantError

from .const import ImageDirectoryErrorReason


class ImageDirectoryError(Exception):
    """Describe why a configured image directory cannot be used."""

    def __init__(
        self,
        reason: ImageDirectoryErrorReason,
        configured_path: str,
        detail: str | None = None,
    ) -> None:
        """Store the reason and the configured directory."""
        self.reason = reason
        message = (
            f"Image directory {configured_path!r}: {reason.value.replace('_', ' ')}"
        )
        if detail:
            message = f"{message} ({detail})"
        super().__init__(message)


class BlockingTaskRunning(HomeAssistantError):
    """Blocking task running whilst checking for state."""


class CoordinatorTimeout(HomeAssistantError):
    """Gathering mesh data timed out."""


class GeneralException(HomeAssistantError):
    """A currently untracked exception was encountered."""
