"""Repairs."""

# region #-- imports --#

from __future__ import annotations

import copy
import logging
from typing import TYPE_CHECKING, Any, cast

import voluptuous as vol
from awesomeversion import AwesomeVersion
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant, State
from homeassistant.core import __version__ as HA_VERSION
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import selector
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.issue_registry import IssueSeverity

from .const import (
    CONF_DEVICE_TRACKERS,
    CONF_DEVICE_TRACKERS_TO_REMOVE,
    CONF_UI_DEVICES,
    CONF_UI_DEVICES_TO_REMOVE,
    CONF_UI_PLACEHOLDER_DEVICE_ID,
    DOMAIN,
    ISSUE_MESH_DEVICE_DB_FAILURE,
    ISSUE_MISSING_DEVICE_TRACKER,
    ISSUE_MISSING_UI_DEVICE,
    ISSUE_TRACKER_UI_DEVICE_CONFLICT,
)

if TYPE_CHECKING:
    from .coordinator import LinksysVelopConfigEntry

from .helpers import (
    get_device_labels,
    get_tracker_ui_device_conflicts,
    remove_velop_device_from_registry,
)
from .logger import Logger

# endregion


_LOGGER: Logger = Logger(logging.getLogger(__name__))


def update_mesh_device_db_failure_issue(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    coordinator: str,
    *,
    failed: bool,
) -> None:
    """Create or clear the shared mesh database failure issue."""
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
    """Create a Home Assistant issue for a missing UI device."""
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


def create_tracker_issue(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    entity: er.RegistryEntry,
    tracker_id: str,
) -> None:
    """Create a Home Assistant issue for a missing device tracker."""
    name = entity.name or entity.original_name or ""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_MISSING_DEVICE_TRACKER}::{config_entry.entry_id}::{tracker_id}",
        config_entry_id=config_entry.entry_id,
        data={
            "config_entry": config_entry.entry_id,
            "device_id": entity.entity_id,
            "device_name": name,
            "velop_id": tracker_id,
        },
        is_fixable=True,
        is_persistent=False,
        severity=IssueSeverity.ERROR,
        translation_key=ISSUE_MISSING_DEVICE_TRACKER,
        translation_placeholders={"device_name": name},
    )
    issue_registry = ir.async_get(hass)
    legacy_issue = issue_registry.async_get_issue(DOMAIN, ISSUE_MISSING_DEVICE_TRACKER)
    if legacy_issue and legacy_issue.data:
        if (
            legacy_issue.data.get("config_entry") == config_entry.entry_id
            and legacy_issue.data.get("velop_id") == tracker_id
        ):
            issue_registry.async_delete(DOMAIN, ISSUE_MISSING_DEVICE_TRACKER)


def create_or_clear_tracker_ui_device_conflict_issues(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry
) -> None:
    """Create or clear repair issues for overlapping device selections.

    :param hass: The Home Assistant instance.
    :param config_entry: The integration config entry to inspect.
    """
    conflicts = get_tracker_ui_device_conflicts(
        config_entry.options.get(CONF_DEVICE_TRACKERS, []),
        config_entry.options.get(CONF_UI_DEVICES, []),
        config_entry.data.get(CONF_UI_PLACEHOLDER_DEVICE_ID),
    )
    issue_registry = ir.async_get(hass)
    issue_prefix = f"{ISSUE_TRACKER_UI_DEVICE_CONFLICT}::{config_entry.entry_id}"
    issue_id_prefix = f"{issue_prefix}::"
    expected_issue_ids = {f"{issue_id_prefix}{device_id}" for device_id in conflicts}

    for domain, existing_issue_id in tuple(issue_registry.issues):
        if domain != DOMAIN:
            continue
        if existing_issue_id == issue_prefix or (
            existing_issue_id.startswith(issue_id_prefix)
            and existing_issue_id not in expected_issue_ids
        ):
            issue_registry.async_delete(DOMAIN, existing_issue_id)

    mesh_snapshot = config_entry.runtime_data.coordinator_general.data
    device_labels = (
        get_device_labels(mesh_snapshot.devices) if mesh_snapshot is not None else {}
    )

    for device_id in conflicts:
        device_name = device_labels.get(device_id, device_id)
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{issue_id_prefix}{device_id}",
            config_entry_id=config_entry.entry_id,
            data={
                "config_entry": config_entry.entry_id,
                "device_id": device_id,
                "device_name": device_name,
            },
            is_fixable=True,
            is_persistent=True,
            severity=IssueSeverity.WARNING,
            translation_key=ISSUE_TRACKER_UI_DEVICE_CONFLICT,
            translation_placeholders={
                "flow_name": config_entry.title,
                "device_name": device_name,
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create flow."""
    if issue_id.startswith(ISSUE_MISSING_DEVICE_TRACKER):
        return IssueMissingDeviceTrackerRepairFlow()

    if issue_id.startswith(ISSUE_MISSING_UI_DEVICE):
        return IssueMissingUIDeviceRepairFlow()

    if issue_id.startswith(ISSUE_TRACKER_UI_DEVICE_CONFLICT):
        return IssueTrackerUIDeviceConflictRepairFlow()

    raise ValueError(f"unknown repair {issue_id}")


class IssueMissingDeviceTrackerRepairFlow(RepairsFlow):
    """Handler for fixing a device tracker."""

    async def async_step_init(
        self, _: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm_removal()

    async def async_step_confirm_removal(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            repair_data = self.data or {}
            device_id = str(repair_data.get("device_id", ""))
            config_entry_id = str(repair_data.get("config_entry", ""))
            velop_id = str(repair_data.get("velop_id", ""))
            entity_registry: er.EntityRegistry = er.async_get(self.hass)
            tracker_entity: er.RegistryEntry | None = entity_registry.async_get(
                device_id
            )
            if tracker_entity is not None:
                # region # -- cleanup the config entry --#
                config_entry: LinksysVelopConfigEntry | None = (
                    self.hass.config_entries.async_get_entry(config_entry_id)
                )
                if config_entry is not None:
                    new_options = copy.deepcopy(dict(config_entry.options))
                    tracked_devices = new_options.get(CONF_DEVICE_TRACKERS, [])
                    if (
                        isinstance(tracked_devices, list)
                        and velop_id in tracked_devices
                    ):
                        new_options[CONF_DEVICE_TRACKERS] = [
                            tracked_id
                            for tracked_id in tracked_devices
                            if tracked_id != velop_id
                        ]
                        self.hass.config_entries.async_update_entry(
                            config_entry,
                            options=new_options,
                        )
                # endregion

                # region #-- disassociate mac with mesh --#
                tracker_state: State | None = self.hass.states.get(
                    tracker_entity.entity_id
                )
                if tracker_state is not None:
                    tracker_mac: str | None = tracker_state.attributes.get("mac")
                    if tracker_mac is not None and tracker_entity.device_id is not None:
                        device_registry: dr.DeviceRegistry = dr.async_get(self.hass)
                        # region #-- TODO: remove this bound when the minimum HA version is bumped --#
                        if AwesomeVersion(HA_VERSION) >= AwesomeVersion("2026.9.0"):
                            mesh_device: dr.DeviceEntry | None = (
                                device_registry.async_get(
                                    tracker_entity.device_id,
                                    include_child_devices=False,
                                )
                            )
                        else:
                            mesh_device: dr.DeviceEntry | None = cast(
                                dr.DeviceEntry,
                                device_registry.async_get(tracker_entity.device_id),
                            )
                        # endregion
                        if mesh_device is not None:
                            connections: set[tuple[str, str]] = mesh_device.connections
                            connections.discard(
                                (
                                    dr.CONNECTION_NETWORK_MAC,
                                    dr.format_mac(tracker_mac),
                                )
                            )
                            device_registry.async_update_device(
                                mesh_device.id,
                                new_connections=connections,
                            )
                # endregion

                # region #-- remove entity from registry --#
                entity_registry.async_remove(tracker_entity.entity_id)
                # endregion

            return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="confirm_removal",
            data_schema=cast(Any, vol.Schema({})),
            description_placeholders={
                "device_name": str((self.data or {}).get("device_name", ""))
            },
        )


class IssueMissingUIDeviceRepairFlow(RepairsFlow):
    """Handler for fixing a missing UI device."""

    async def async_step_init(
        self, _: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm_removal()

    async def async_step_confirm_removal(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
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


class IssueTrackerUIDeviceConflictRepairFlow(RepairsFlow):
    """Resolve devices selected as both trackers and UI devices."""

    async def async_step_init(
        self, _: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Start the conflict resolution step."""
        return await self.async_step_resolve()

    async def async_step_resolve(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Display and process device role choices."""
        repair_data = self.data or {}
        entry_id = str(repair_data.get("config_entry", ""))
        device_id = str(repair_data.get("device_id", ""))
        device_name = str(repair_data.get("device_name", device_id))
        config_entry = self.hass.config_entries.async_get_entry(entry_id)
        if config_entry is None:
            ir.async_get(self.hass).async_delete(DOMAIN, self.issue_id)
            return self.async_create_entry(title="", data={})

        conflicts = get_tracker_ui_device_conflicts(
            config_entry.options.get(CONF_DEVICE_TRACKERS, []),
            config_entry.options.get(CONF_UI_DEVICES, []),
            config_entry.data.get(CONF_UI_PLACEHOLDER_DEVICE_ID),
        )
        if device_id not in conflicts:
            ir.async_get(self.hass).async_delete(DOMAIN, self.issue_id)
            return self.async_create_entry(title="", data={})

        if user_input is not None:
            winner = user_input["device_role"]
            if winner not in ("tracker", "ui_device"):
                raise ValueError(f"Unexpected conflict resolution: {winner}")

            new_options = copy.deepcopy(dict(config_entry.options))
            trackers = list(new_options.get(CONF_DEVICE_TRACKERS, []))
            ui_devices = list(new_options.get(CONF_UI_DEVICES, []))
            new_data = copy.deepcopy(dict(config_entry.data))
            trackers_to_remove = list(new_data.get(CONF_DEVICE_TRACKERS_TO_REMOVE, []))
            ui_devices_to_remove = list(new_data.get(CONF_UI_DEVICES_TO_REMOVE, []))

            if winner == "tracker":
                ui_devices = [
                    ui_device_id
                    for ui_device_id in ui_devices
                    if ui_device_id != device_id
                ]
                if device_id not in ui_devices_to_remove:
                    ui_devices_to_remove.append(device_id)
            else:
                trackers = [
                    tracker_id for tracker_id in trackers if tracker_id != device_id
                ]
                if device_id not in trackers_to_remove:
                    trackers_to_remove.append(device_id)

            new_options[CONF_DEVICE_TRACKERS] = trackers
            new_options[CONF_UI_DEVICES] = ui_devices
            new_data[CONF_DEVICE_TRACKERS_TO_REMOVE] = trackers_to_remove
            new_data[CONF_UI_DEVICES_TO_REMOVE] = ui_devices_to_remove
            self.hass.config_entries.async_update_entry(
                config_entry,
                data=new_data,
                options=new_options,
            )
            ir.async_get(self.hass).async_delete(DOMAIN, self.issue_id)
            self.hass.config_entries.async_schedule_reload(config_entry.entry_id)
            return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="resolve",
            data_schema=cast(
                Any,
                vol.Schema(
                    {
                        vol.Required("device_role"): selector.SelectSelector(
                            config=selector.SelectSelectorConfig(
                                mode=selector.SelectSelectorMode.DROPDOWN,
                                options=["tracker", "ui_device"],
                                translation_key="tracker_ui_device_conflict",
                            )
                        )
                    }
                ),
            ),
            description_placeholders={"device_name": device_name},
        )
