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
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import service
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
    admin_service: bool = False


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


def _get_unique_device(mesh: MeshSnapshot, value: str) -> DeviceEntity:
    """Find exactly one mesh device by its name or unique ID."""
    devices = _get_device(mesh, value)
    if not devices:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device": value},
        )

    if len(devices) == 1:
        return devices[0]

    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_unique",
        translation_placeholders={
            "device": value,
            "num_found": str(len(devices)),
        },
    )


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

    device_to_delete = _get_unique_device(mesh_data, device)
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

    target_device = _get_unique_device(mesh_data, device)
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

    await target_device.async_set_parental_control_rules(rules_to_apply, pause)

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

    target_device = _get_unique_device(mesh_data, device)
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
    await target_device.async_set_parental_control_rules(rules_to_apply)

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
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="reboot_acknowledgement_required",
        )

    node_primary: NodeEntity | None = next(
        (node for node in mesh_data.nodes if node.type == NodeType.PRIMARY),
        None,
    )
    if node_primary is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="primary_node_unavailable",
        )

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

    device_to_rename = _get_unique_device(mesh_data, device)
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
        admin_service=True,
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
        admin_service=True,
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
        admin_service=True,
    ),
    "reboot_mesh": ServiceDetails(
        schema=vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Optional("acknowledge"): bool,
            }
        ),
        action=reboot_mesh,
        admin_service=True,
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
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="mesh_data_unavailable",
        )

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
        _LOGGER.exception("Unexpected error executing %s.%s", DOMAIN, call.service)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="service_failed",
            translation_placeholders={"action": call.service},
        ) from err

    _LOGGER.debug("exited")


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's services with Home Assistant.

    :param hass: Home Assistant instance.
    """

    _LOGGER.debug("registering services")
    for service_name, service_details in SERVICES.items():
        service_func = functools.partial(_async_service_call, hass)
        schema = cast(Any, service_details.schema)
        if service_details.admin_service:
            service.async_register_admin_service(
                hass,
                DOMAIN,
                service_name,
                service_func,
                schema=schema,
            )
        else:
            hass.services.async_register(
                domain=DOMAIN,
                service=service_name,
                service_func=service_func,
                schema=schema,
            )
