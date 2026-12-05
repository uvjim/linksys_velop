"""Exceptions."""

from homeassistant.exceptions import HomeAssistantError


class BlockingTaskRunning(HomeAssistantError):
    """Blocking task running whilst checking for state."""


class CoordinatorTimeout(HomeAssistantError):
    """Gathering mesh data timed out."""


class GeneralException(HomeAssistantError):
    """A currently untracked exception was encountered."""
