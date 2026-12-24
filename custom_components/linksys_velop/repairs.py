"""Repairs."""

# region #-- imports --#

from __future__ import annotations

import copy
import logging
from typing import TYPE_CHECKING, Any, cast

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.issue_registry import IssueSeverity

from .const import (
    CONF_UI_DEVICES,
    DOMAIN,
    ISSUE_IMAGE_DIRECTORY,
    ISSUE_MESH_DEVICE_DB_FAILURE,
    ISSUE_MISSING_DEVICE_TRACKER,
    ISSUE_MISSING_UI_DEVICE,
    ISSUE_TRACKER_UI_DEVICE_CONFLICT,
)
from .exceptions import ImageDirectoryError
from .helpers import remove_velop_device_from_registry

if TYPE_CHECKING:
    from .coordinator import LinksysVelopConfigEntry

# endregion

_LOGGER = logging.getLogger(__name__)


def update_image_directory_issue(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    error: ImageDirectoryError | None,
) -> None:
    """Create or clear the repair for the image folder.

    :param hass: The Home Assistant instance.
    :param config_entry: The settings for this mesh.
    :param error: The folder problem, or None if the folder is usable or not set.
    """
    registry = ir.async_get(hass)
    issue_id = f"{ISSUE_IMAGE_DIRECTORY}::{config_entry.entry_id}"
    if error is None:
        registry.async_delete(DOMAIN, issue_id)
        return

    translation_key = f"{ISSUE_IMAGE_DIRECTORY}_{error.reason.value}"
    previous = registry.async_get_issue(DOMAIN, issue_id)
    if previous is None or previous.translation_key != translation_key:
        _LOGGER.warning("Unable to use Linksys image directory: %s", error)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=config_entry.entry_id,
        is_fixable=False,
        is_persistent=False,
        severity=IssueSeverity.WARNING,
        translation_key=translation_key,
        translation_placeholders={"name": config_entry.title},
    )


def update_mesh_device_db_failure_issue(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    coordinator: str,
    *,
    failed: bool,
) -> None:
    """Update the shared repair for a mesh database problem.

    The repair is cleared when no part of the integration is reporting a problem.

    :param hass: The Home Assistant instance.
    :param config_entry: The settings for this mesh.
    :param coordinator: The name of the part reporting the result.
    :param failed: Whether the mesh reported a database problem.
    """
    issue_registry = ir.async_get(hass)
    issue_id = f"{ISSUE_MESH_DEVICE_DB_FAILURE}::{config_entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    reporting_coordinators: set[str] = set()
    if issue is not None and issue.data is not None:
        existing_coordinators = issue.data.get("coordinators", "")
        if isinstance(existing_coordinators, str):
            reporting_coordinators.update(
                name for name in existing_coordinators.split(",") if name
            )

    if failed:
        if coordinator in reporting_coordinators:
            return
        reporting_coordinators.add(coordinator)
    else:
        if coordinator not in reporting_coordinators:
            return
        reporting_coordinators.remove(coordinator)
        if not reporting_coordinators:
            issue_registry.async_delete(DOMAIN, issue_id)
            return

    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=config_entry.entry_id,
        data={
            "config_entry": config_entry.entry_id,
            "coordinators": ",".join(sorted(reporting_coordinators)),
        },
        is_fixable=False,
        is_persistent=True,
        severity=IssueSeverity.ERROR,
        translation_key=ISSUE_MESH_DEVICE_DB_FAILURE,
    )


def create_missing_ui_issue(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    device: DeviceEntry,
    ui_id: str,
) -> None:
    """Create a repair for a missing UI device.

    :param hass: The Home Assistant instance.
    :param config_entry: The settings for this mesh.
    :param device: The missing device's Home Assistant record.
    :param ui_id: The device's ID on the mesh.
    """
    name = device.name_by_user or device.name
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_MISSING_UI_DEVICE}::{ui_id}",
        data={
            "config_entry": config_entry.entry_id,
            "device_name": name,
            "velop_id": ui_id,
        },
        is_fixable=True,
        is_persistent=False,
        severity=IssueSeverity.WARNING,
        translation_key=ISSUE_MISSING_UI_DEVICE,
        translation_placeholders={"device_name": str(name)},
    )


def clear_obsolete_tracker_issues(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry
) -> None:
    """Clear old tracker repairs belonging to this mesh.

    :param hass: The Home Assistant instance.
    :param config_entry: The settings for this mesh.
    """
    issue_registry = ir.async_get(hass)
    entry_id = config_entry.entry_id
    conflict_prefix = f"{ISSUE_TRACKER_UI_DEVICE_CONFLICT}::{entry_id}"
    tracker_prefix = f"{ISSUE_MISSING_DEVICE_TRACKER}::{entry_id}::"

    for (domain, issue_id), issue in tuple(issue_registry.issues.items()):
        if domain != DOMAIN:
            continue
        if (
            issue_id == conflict_prefix
            or issue_id.startswith(f"{conflict_prefix}::")
            or issue_id.startswith(tracker_prefix)
            or (
                issue_id == ISSUE_MISSING_DEVICE_TRACKER
                and issue.data is not None
                and issue.data.get("config_entry") == entry_id
            )
        ):
            issue_registry.async_delete(domain, issue_id)


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the steps for fixing a repair.

    :param hass: The Home Assistant instance.
    :param issue_id: The ID of the repair to fix.
    :param data: Extra information supplied with the repair, if any.
    :returns: The steps for fixing a missing UI device.
    :raises ValueError: If the repair is not recognised.
    """
    if issue_id.startswith(ISSUE_MISSING_UI_DEVICE):
        return IssueMissingUIDeviceRepairFlow()

    raise ValueError(f"unknown repair {issue_id}")


class IssueMissingUIDeviceRepairFlow(RepairsFlow):
    """Handler for fixing a missing UI device."""

    async def async_step_init(
        self, _: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Show the first step for removing a missing UI device.

        :param _: Information supplied by Home Assistant, if any.
        :returns: The form asking for confirmation.
        """
        return await self.async_step_confirm_removal()

    async def async_step_confirm_removal(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask for confirmation and remove the missing UI device.

        :param user_input: The submitted form, or None when first shown.
        :returns: The confirmation form or the completed repair result.
        """
        if user_input is not None:
            repair_data = self.data or {}
            velop_id = str(repair_data.get("velop_id", ""))
            config_entry_id = str(repair_data.get("config_entry", ""))

            # -- remove from the registry --#
            remove_velop_device_from_registry(
                self.hass,
                velop_id,
                config_entry_id,
            )

            # region # -- cleanup the config entry --#
            config_entry: LinksysVelopConfigEntry | None = (
                self.hass.config_entries.async_get_entry(config_entry_id)
            )
            if config_entry is not None:
                new_options = copy.deepcopy(dict(config_entry.options))
                ui_devices = new_options.get(CONF_UI_DEVICES, [])
                if isinstance(ui_devices, list) and velop_id in ui_devices:
                    new_options[CONF_UI_DEVICES] = [
                        ui_id for ui_id in ui_devices if ui_id != velop_id
                    ]
                    self.hass.config_entries.async_update_entry(
                        config_entry,
                        options=new_options,
                    )
            # endregion

            return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="confirm_removal",
            data_schema=cast(Any, vol.Schema({})),
            description_placeholders={
                "device_name": str((self.data or {}).get("device_name", ""))
            },
        )
