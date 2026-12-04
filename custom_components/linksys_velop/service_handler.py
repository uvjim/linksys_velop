"""Manage the services for the Linksys Velop integration."""

# region #-- imports --#
from __future__ import annotations

import functools
import logging
import uuid
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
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


SERVICES: dict[str, Any] = {
    "delete_device": {
        "schema": vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
            }
        )
    },
    "device_internet_access": {
        "schema": vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
                vol.Required("pause"): bool,
            }
        )
    },
    "device_internet_rules": {
        "schema": vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
                vol.Optional("sunday"): list,
                vol.Optional("monday"): list,
                vol.Optional("tuesday"): list,
                vol.Optional("wednesday"): list,
                vol.Optional("thursday"): list,
                vol.Optional("friday"): list,
                vol.Optional("saturday"): list,
            }
        )
    },
    "reboot_mesh": {
        "schema": vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Optional("acknowledge"): bool,
            }
        )
    },
    "reboot_node": {
        "schema": vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("node_name"): str,
                vol.Optional("is_primary"): bool,
            }
        )
    },
    "rename_device": {
        "schema": vol.Schema(
            {
                vol.Required("mesh"): str,
                vol.Required("device"): str,
                vol.Required("new_name"): str,
            }
        )
    },
}


def deprectated_service(solution: str):
    """Mark a service as deprecated."""

    def deprecated_decorator(func):
        """Decorate the function."""

        @functools.wraps(func)
        def deprecated_wrapper(self, *args, **kwargs):
            """Wrap for the original function."""
            logger = logging.getLogger(func.__module__)
            log_formatter = getattr(self, "_log_formatter", None)
            if log_formatter is not None:
                logger.warning(
                    log_formatter.format(
                        "The service %s.%s has been deprecated. %s",
                        include_caller=False,
                    ),
                    DOMAIN,
                    func.__name__,
                    solution,
                )

            return func(self, *args, **kwargs)

        return deprecated_wrapper

    return deprecated_decorator


class LinksysVelopServiceHandler:
    """Define and action serice calls."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise."""
        self._hass: HomeAssistant = hass

    def _get_device(self, mesh: MeshSnapshot, value: str) -> list[DeviceEntity] | None:
        """Get a device from the Mesh based on name or unique ID.

        N.B. this uses the devices from the last poll to retrieve
        details.
        """
        ret: list[DeviceEntity] | None = None

        try:
            _ = uuid.UUID(value)
            ret = [
                device
                for device in mesh.devices
                if getattr(device, "unique_id", "").lower() == value.lower()
            ]
        except ValueError:
            ret = [
                device
                for device in mesh.devices
                if getattr(device, "name", "").lower() == value.lower()
            ]

        return ret or None

    async def _async_service_call(self, call: ServiceCall) -> None:
        """Call the required method based on the given argument.

        :param call: the service call that should be made
        :return: None
        """

        args = call.data.copy()
        config_entry_id: str | None = args.pop("mesh")
        if config_entry_id is not None:
            config_entry: LinksysVelopConfigEntry | None
            if (
                config_entry := self._hass.config_entries.async_get_entry(
                    config_entry_id
                )
            ) is None:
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
            if (method := getattr(self, call.service, None)) is not None:
                try:
                    await method(**args, config_entry=config_entry)
                except MeshInvalidInput as exc:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="invalid_input",
                        translation_placeholders={
                            "action": call.service,
                            "original_msg": str(exc),
                        },
                    ) from exc
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("%s", err)

        _LOGGER.debug("exited")

    def register_services(self) -> None:
        """Register the services."""
        for service_name, service_details in SERVICES.items():
            self._hass.services.async_register(
                domain=DOMAIN,
                service=service_name,
                service_func=self._async_service_call,
                schema=service_details.get("schema", None),
            )

    def unregister_services(self) -> None:
        """Unregister the services."""
        for service_name in SERVICES:
            self._hass.services.async_remove(domain=DOMAIN, service=service_name)

    async def delete_device(
        self, config_entry: LinksysVelopConfigEntry, **kwargs
    ) -> None:
        """Remove a device from the device list on the mesh."""
        _LOGGER.debug("entered, kwargs: %s", kwargs)

        mesh_data = config_entry.runtime_data.coordinator.data.mesh
        if mesh_data is None:
            return

        device: list[DeviceEntity] | None = self._get_device(
            mesh_data,
            kwargs.get("device", ""),
        )
        if device is None:
            raise MeshInvalidInput(
                f"Unknown device: {kwargs.get('device', '')}"
            ) from None

        # only make the request to rename if they are different
        if len(device) > 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_unique",
                translation_placeholders={
                    "device": kwargs.get("device", ""),
                    "num_found": str(len(device)),
                },
            )

        try:
            await device[0].async_delete()
        except Exception as exc:
            raise MeshInvalidInput(str(exc)) from exc

        _LOGGER.debug("exited")

    async def device_internet_access(
        self, config_entry: LinksysVelopConfigEntry, **kwargs
    ) -> None:
        """Change state of Internet access for a device."""
        _LOGGER.debug("entered, %s", kwargs)

        mesh_data = config_entry.runtime_data.coordinator.data.mesh
        if mesh_data is None:
            return
        device: list[DeviceEntity] | None = self._get_device(
            mesh_data, kwargs.get("device", "")
        )
        if device is None:
            raise MeshInvalidInput(
                f"Unknown device: {kwargs.get('device', '')}"
            ) from None

        rules_to_apply: dict[str, str | None] = {}
        for weekday in Weekdays:
            rules_to_apply[weekday.name.lower()] = (
                None
                if not kwargs.get("pause", False)
                else str(
                    ParentalControl.binary_to_human_readable(
                        ParentalControl.all_paused_schedule().get(
                            weekday.name.lower(), ""
                        )
                    )
                )
            )

        await device[0].async_set_parental_control_rules(
            rules_to_apply, bool(kwargs.get("pause", False))
        )

        _LOGGER.debug("exited")

    async def device_internet_rules(
        self, config_entry: LinksysVelopConfigEntry, **kwargs
    ) -> None:
        """Set Parental Control rules for the device."""
        _LOGGER.debug("entered, %s", kwargs)

        mesh_data = config_entry.runtime_data.coordinator.data.mesh
        if mesh_data is None:
            return

        device: list[DeviceEntity] | None = self._get_device(
            mesh_data, kwargs.get("device", "")
        )
        if device is None:
            raise MeshInvalidInput(
                f"Unknown device: {kwargs.get('device', '')}"
            ) from None

        def _process_times() -> dict[str, str | None]:
            """Process the times from the service call."""
            ret: dict[str, str | None] = {}

            for day in Weekdays:
                times: list[str] = kwargs.get(day.name.lower(), [])
                if times:
                    times = ["00:00-00:00" if t == "all_day" else t for t in times]
                    ret[day.name.lower()] = ",".join(times)
                else:
                    ret[day.name.lower()] = None

            return ret

        rules_to_apply: dict[str, str | None] = _process_times()
        _LOGGER.debug("rules_to_apply: %s", rules_to_apply)

        await device[0].async_set_parental_control_rules(rules_to_apply)

        _LOGGER.debug("exited")

    async def reboot_mesh(
        self, config_entry: LinksysVelopConfigEntry, **kwargs
    ) -> None:
        """Instruct the whole mesh to reboot.

        This service is really only offered for those that do not want to allow a button
        to be available in the frontend.
        """

        if not kwargs.get("acknowledge", False):
            raise MeshInvalidInput(
                "You must acknowledge the warning to issue the reboot."
            ) from None

        mesh_data = config_entry.runtime_data.coordinator.data.mesh
        if mesh_data is None:
            return

        node_primary: NodeEntity | None = next(
            (node for node in mesh_data.nodes if node.type == NodeType.PRIMARY),
            None,
        )

        if node_primary is None:
            raise MeshInvalidInput("Unable to find the primary node.") from None

        # region #-- flag reboot and send event --#
        config_entry.runtime_data.blocking_tasks.add(BlockingTasks.REBOOT)
        if EventSubTypes.MESH_REBOOTING.value in config_entry.options.get(
            CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
        ):
            async_dispatcher_send(
                self._hass,
                f"{DOMAIN}_{EventSubTypes.MESH_REBOOTING.value}",
            )
        # endregion

        await node_primary.async_reboot(
            force=kwargs.get("acknowledge", False), wait=True
        )

        # region #-- flag reboot complete and send event --#
        config_entry.runtime_data.blocking_tasks.remove(BlockingTasks.REBOOT)
        if EventSubTypes.MESH_REBOOTED.value in config_entry.options.get(
            CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
        ):
            async_dispatcher_send(
                self._hass,
                f"{DOMAIN}_{EventSubTypes.MESH_REBOOTED.value}",
            )
        # endregion

    async def reboot_node(
        self, config_entry: LinksysVelopConfigEntry, **kwargs
    ) -> None:
        """Instruct the mesh to restart a node.

        N.B. Rebooting the primary node will cause all nodes to reboot. To reboot the primary node you should also
        turn the is_primary toggle on.
        """
        _LOGGER.debug("entered, kwargs: %s", kwargs)

        mesh_data = config_entry.runtime_data.coordinator.data.mesh
        if mesh_data is None:
            return

        node_selected: NodeEntity | None = next(
            (
                node
                for node in mesh_data.nodes
                if node.name == kwargs.get("node_name", "")
            ),
            None,
        )
        if node_selected is None:
            raise MeshInvalidInput(
                f"Unknown node: {kwargs.get('node_name', '')}"
            ) from None

        if node_selected.type == NodeType.SECONDARY:
            _LOGGER.warning(
                "The service %s.%s has been deprecated. %s",
                DOMAIN,
                "reboot_node",
                "Use the button available on the node device.",
            )

        # region #-- flag the reboot --#
        if kwargs.get("is_primary", False):
            config_entry.runtime_data.blocking_tasks.add(BlockingTasks.REBOOT)
            if EventSubTypes.MESH_REBOOTING.value in config_entry.options.get(
                CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
            ):
                async_dispatcher_send(
                    self._hass,
                    f"{DOMAIN}_{EventSubTypes.MESH_REBOOTING.value}",
                )
        # endregion

        await node_selected.async_reboot(
            force=kwargs.get("is_primary", False), wait=True
        )

        # region #-- flag reboot complete and send event --#
        if kwargs.get("is_primary", False):
            config_entry.runtime_data.blocking_tasks.remove(BlockingTasks.REBOOT)
            if EventSubTypes.MESH_REBOOTED.value in config_entry.options.get(
                CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
            ):
                async_dispatcher_send(
                    self._hass,
                    f"{DOMAIN}_{EventSubTypes.MESH_REBOOTED.value}",
                )
        # endregion

        _LOGGER.debug("exited")

    async def rename_device(
        self, config_entry: LinksysVelopConfigEntry, **kwargs
    ) -> None:
        """Rename a device on the Mesh."""
        _LOGGER.debug("entered, kwargs: %s", kwargs)

        mesh_data = config_entry.runtime_data.coordinator.data.mesh
        if mesh_data is None:
            return

        device: list[DeviceEntity] | None = self._get_device(
            mesh_data, kwargs.get("device", "")
        )
        if device is None:
            raise MeshInvalidInput(
                f"Unknown device: {kwargs.get('device', '')}"
            ) from None

        # only make the request to rename if they are different
        if len(device) > 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_unique",
                translation_placeholders={
                    "device": kwargs.get("device", ""),
                    "num_found": str(len(device)),
                },
            )

        if (
            device[0].name != kwargs.get("new_name")
            and kwargs.get("new_name") is not None
        ):
            _LOGGER.debug("renaming device: %s", device[0].unique_id)
            await device[0].async_rename(str(kwargs.get("new_name")))

        _LOGGER.debug("exited")
