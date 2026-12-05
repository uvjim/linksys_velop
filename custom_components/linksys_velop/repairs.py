"""Repairs."""

# region #-- imports --#
import copy
import logging
from typing import Any, cast

import voluptuous as vol
from awesomeversion import AwesomeVersion
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, State
from homeassistant.core import __version__ as HA_VERSION
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_DEVICE_TRACKERS,
    CONF_UI_DEVICES,
    ISSUE_MISSING_DEVICE_TRACKER,
    ISSUE_MISSING_UI_DEVICE,
)
from .helpers import remove_velop_device_from_registry
from .logger import Logger

# endregion


_LOGGER: Logger = Logger(logging.getLogger(__name__))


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
                config_entry: ConfigEntry | None = (
                    self.hass.config_entries.async_get_entry(
                        config_entry_id
                    )
                )
                if config_entry is not None:
                    new_options = copy.deepcopy(dict(config_entry.options))
                    tracked_devices = new_options.get(CONF_DEVICE_TRACKERS, [])
                    if isinstance(tracked_devices, list) and velop_id in tracked_devices:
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
            config_entry: ConfigEntry | None = self.hass.config_entries.async_get_entry(
                config_entry_id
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
