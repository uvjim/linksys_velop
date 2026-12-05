"""Manage the services for the Linksys Velop integration."""

# region #-- imports --#
from __future__ import annotations

import functools
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pyvelop.exceptions import MeshInvalidInput
from pyvelop.mesh import MeshSnapshot
from pyvelop.mesh_entity import (
    DeviceEntity,
    NodeEntity,
    NodeType,
    ParentalControl,
    Weekdays,
)

from .const import CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS, DOMAIN, EventSubTypes
from .coordinator import BlockingTasks, LinksysVelopConfigEntry
from .logger import Logger

# endregion


_LOGGER: Logger = Logger(logging.getLogger(__name__))
_WARNED_DEPRECATED_SERVICES: set[str] = set()

ServiceAction = Callable[..., Awaitable[None]]


@dataclass(frozen=True)
class ServiceDetails:
    """Details for registering a service."""

    schema: vol.Schema
    action: ServiceAction
    deprecated_message: str | None = None


def _get_device(mesh: MeshSnapshot, value: str) -> tuple[DeviceEntity, ...] | None:
    """Find a mesh device by its name or unique ID.

    This searches the devices from the last mesh poll.

    :param mesh: Latest snapshot of the mesh.
    :param value: Device name or unique ID to find.
    :return: Matching devices as a tuple, or ``None`` if there are no matches.
    """
    ret: tuple[DeviceEntity, ...] | None
    try:
        _ = uuid.UUID(value)
        ret = tuple(
            device
            for device in mesh.devices
            if getattr(device, "unique_id", "").lower() == value.lower()
        )
    except ValueError:
        ret = tuple(
            device
            for device in mesh.devices
            if getattr(device, "name", "").lower() == value.lower()
        )

    return ret or None


async def delete_device(
    _hass: HomeAssistant,
    _config_entry: LinksysVelopConfigEntry,
    mesh_data: MeshSnapshot,
    *,
    device: str,
) -> None:
    """Remove a device from the mesh.

    :param _hass: Home Assistant instance; unused by this action.
    :param _config_entry: Configuration entry; unused by this action.
    :param mesh_data: Latest snapshot of the selected mesh.
    :param device: Device name or unique ID.
    """
    _LOGGER.debug("entered, device: %s", device)

    devices = _get_device(mesh_data, device)
    if not devices:
        raise MeshInvalidInput(f"Unknown device: {device}") from None

    device_to_delete = devices[0]
    if len(devices) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_unique",
            translation_placeholders={
                "device": device,
                "num_found": str(len(devices)),
            },
        )

    await device_to_delete.async_delete()

    _LOGGER.debug("exited")


async def device_internet_access(
    _hass: HomeAssistant,
    _config_entry: LinksysVelopConfigEntry,
    mesh_data: MeshSnapshot,
    *,
    device: str,
    pause: bool,
) -> None:
    """Pause or resume a device's internet access.

    :param _hass: Home Assistant instance; unused by this action.
    :param _config_entry: Configuration entry; unused by this action.
    :param mesh_data: Latest snapshot of the selected mesh.
    :param device: Device name or unique ID.
    :param pause: Whether to pause internet access.
    """
    _LOGGER.debug("entered, device: %s, pause: %s", device, pause)

    devices = _get_device(mesh_data, device)
    if not devices:
        raise MeshInvalidInput(f"Unknown device: {device}") from None

    rules_to_apply: dict[str, str | None] = {}
    for weekday in Weekdays:
        rules_to_apply[weekday.name.lower()] = (
            None
            if not pause
            else str(
                ParentalControl.binary_to_human_readable(
                    ParentalControl.all_paused_schedule().get(weekday.name.lower(), "")
                )
            )
        )

    await devices[0].async_set_parental_control_rules(rules_to_apply, pause)

    _LOGGER.debug("exited")


async def device_internet_rules(
    _hass: HomeAssistant,
    _config_entry: LinksysVelopConfigEntry,
    mesh_data: MeshSnapshot,
    *,
    device: str,
    sunday: list[str] | None = None,
    monday: list[str] | None = None,
    tuesday: list[str] | None = None,
    wednesday: list[str] | None = None,
    thursday: list[str] | None = None,
    friday: list[str] | None = None,
    saturday: list[str] | None = None,
) -> None:
    """Set the times when a device is blocked from the internet.

    :param _hass: Home Assistant instance; unused by this action.
    :param _config_entry: Configuration entry; unused by this action.
    :param mesh_data: Latest snapshot of the selected mesh.
    :param device: Device name or unique ID.
    :param sunday: Blocked times on Sunday.
    :param monday: Blocked times on Monday.
    :param tuesday: Blocked times on Tuesday.
    :param wednesday: Blocked times on Wednesday.
    :param thursday: Blocked times on Thursday.
    :param friday: Blocked times on Friday.
    :param saturday: Blocked times on Saturday.
    """
    _LOGGER.debug("entered, device: %s", device)

    devices = _get_device(mesh_data, device)
    if not devices:
        raise MeshInvalidInput(f"Unknown device: {device}") from None

    times_by_day: dict[str, list[str] | None] = {
        "sunday": sunday,
        "monday": monday,
        "tuesday": tuesday,
        "wednesday": wednesday,
        "thursday": thursday,
        "friday": friday,
        "saturday": saturday,
    }
    rules_to_apply: dict[str, str | None] = {}
    for weekday in Weekdays:
        times = times_by_day[weekday.name.lower()] or []
        if times:
            times = ["00:00-00:00" if time == "all_day" else time for time in times]
            rules_to_apply[weekday.name.lower()] = ",".join(times)
        else:
            rules_to_apply[weekday.name.lower()] = None

    _LOGGER.debug("rules_to_apply: %s", rules_to_apply)
    await devices[0].async_set_parental_control_rules(rules_to_apply)

    _LOGGER.debug("exited")


async def reboot_mesh(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    mesh_data: MeshSnapshot,
    *,
    acknowledge: bool = False,
) -> None:
    """Reboot the whole mesh.

    :param hass: Home Assistant instance used to send mesh reboot events.
    :param config_entry: Configuration entry for the selected mesh.
    :param mesh_data: Latest snapshot of the selected mesh.
    :param acknowledge: Whether the reboot warning has been acknowledged.
    """
    if not acknowledge:
        raise MeshInvalidInput(
            "You must acknowledge the warning to issue the reboot."
        ) from None

    node_primary: NodeEntity | None = next(
        (node for node in mesh_data.nodes if node.type == NodeType.PRIMARY),
        None,
    )
    if node_primary is None:
        raise HomeAssistantError("Unable to find the primary node.")

    config_entry.runtime_data.blocking_tasks.add(BlockingTasks.REBOOT)
    try:
        if EventSubTypes.MESH_REBOOTING.value in config_entry.options.get(
            CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
        ):
            async_dispatcher_send(
                hass,
                f"{DOMAIN}_{EventSubTypes.MESH_REBOOTING.value}",
            )

        await node_primary.async_reboot(force=acknowledge, wait=True)
    finally:
        config_entry.runtime_data.blocking_tasks.remove(BlockingTasks.REBOOT)

    if EventSubTypes.MESH_REBOOTED.value in config_entry.options.get(
        CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
    ):
        async_dispatcher_send(
            hass,
            f"{DOMAIN}_{EventSubTypes.MESH_REBOOTED.value}",
        )


async def rename_device(
    _hass: HomeAssistant,
    _config_entry: LinksysVelopConfigEntry,
    mesh_data: MeshSnapshot,
    *,
    device: str,
    new_name: str,
) -> None:
    """Rename a device on the mesh.

    :param _hass: Home Assistant instance; unused by this action.
    :param _config_entry: Configuration entry; unused by this action.
    :param mesh_data: Latest snapshot of the selected mesh.
    :param device: Device name or unique ID.
    :param new_name: Name to give the device.
    """
    _LOGGER.debug("entered, device: %s, new_name: %s", device, new_name)

    devices = _get_device(mesh_data, device)
    if not devices:
        raise MeshInvalidInput(f"Unknown device: {device}") from None

    device_to_rename = devices[0]
    if len(devices) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_unique",
            translation_placeholders={
                "device": device,
                "num_found": str(len(devices)),
            },
        )

    if device_to_rename.name != new_name:
        _LOGGER.debug("renaming device: %s", device_to_rename.unique_id)
        await device_to_rename.async_rename(new_name)

    _LOGGER.debug("exited")


SERVICES: dict[str, ServiceDetails] = {
    "delete_device": ServiceDetails(
        schema=vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
            }
        ),
        action=delete_device,
    ),
    "device_internet_access": ServiceDetails(
        schema=vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
                vol.Required("pause"): bool,
            }
        ),
        action=device_internet_access,
    ),
    "device_internet_rules": ServiceDetails(
        schema=vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
                vol.Optional("sunday"): [str],
                vol.Optional("monday"): [str],
                vol.Optional("tuesday"): [str],
                vol.Optional("wednesday"): [str],
                vol.Optional("thursday"): [str],
                vol.Optional("friday"): [str],
                vol.Optional("saturday"): [str],
            }
        ),
        action=device_internet_rules,
    ),
    "reboot_mesh": ServiceDetails(
        schema=vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Optional("acknowledge"): bool,
            }
        ),
        action=reboot_mesh,
    ),
    "rename_device": ServiceDetails(
        schema=vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
                vol.Required("new_name"): str,
            }
        ),
        action=rename_device,
    ),
}


async def _async_service_call(hass: HomeAssistant, call: ServiceCall) -> None:
    """Validate a service call and run its action.

    :param hass: Home Assistant instance.
    :param call: Service call to handle.
    """
    if (service_details := SERVICES.get(call.service)) is None:
        raise HomeAssistantError(f"Unknown service: {DOMAIN}.{call.service}")

    if (
        service_details.deprecated_message is not None
        and call.service not in _WARNED_DEPRECATED_SERVICES
    ):
        _WARNED_DEPRECATED_SERVICES.add(call.service)
        _LOGGER.warning(
            "The service %s.%s has been deprecated. %s",
            DOMAIN,
            call.service,
            service_details.deprecated_message,
        )

    args = call.data.copy()
    config_entry_id: str = args.pop("mesh")
    config_entry: LinksysVelopConfigEntry | None
    if (config_entry := hass.config_entries.async_get_entry(config_entry_id)) is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_input",
            translation_placeholders={
                "action": call.service,
                "original_msg": "Invalid Mesh specified",
            },
        ) from None

    _LOGGER.debug("entered, call: %s", call)
    _LOGGER.debug("using %s", config_entry.runtime_data.api)
    mesh_data = config_entry.runtime_data.coordinator.data.mesh
    if mesh_data is None:
        raise HomeAssistantError("Mesh data is not available for the selected mesh.")

    try:
        await service_details.action(hass, config_entry, mesh_data, **args)
    except MeshInvalidInput as exc:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_input",
            translation_placeholders={
                "action": call.service,
                "original_msg": str(exc),
            },
        ) from exc
    except HomeAssistantError:
        raise
    except Exception as err:
        raise HomeAssistantError(
            f"Failed to execute {DOMAIN}.{call.service}: {err}"
        ) from err

    _LOGGER.debug("exited")


def register_services(hass: HomeAssistant) -> None:
    """Register the integration's services with Home Assistant.

    :param hass: Home Assistant instance.
    """
    for service_name, service_details in SERVICES.items():
        hass.services.async_register(
            domain=DOMAIN,
            service=service_name,
            service_func=functools.partial(_async_service_call, hass),
            # Home Assistant's service typing uses probatio, while this integration
            # continues to build schemas with Voluptuous.
            schema=cast(Any, service_details.schema),
        )


def unregister_services(hass: HomeAssistant) -> None:
    """Remove the integration's services from Home Assistant.

    :param hass: Home Assistant instance.
    """
    for service_name in SERVICES:
        hass.services.async_remove(domain=DOMAIN, service=service_name)
