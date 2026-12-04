"""Switch entities for Linksys Velop."""

# region #-- imports --#
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, cast, override

from homeassistant.components.switch import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyvelop.mesh import Mesh, MeshSnapshot
from pyvelop.mesh_attribute import MeshAttribute
from pyvelop.mesh_entity import DeviceEntity, ParentalControl, Weekdays

from . import LinksysVelopConfigEntry
from .const import CONF_UI_DEVICES
from .coordinator import (
    CoordinatorTimers,
    LinksysVelopDataUpdateCoordinatorMultiUse,
)
from .entities import (
    EntityType,
    LinksysVelopEntityContext,
    LinksysVelopEntityDescription,
    LinksysVelopMultiUseEntity,
    TargetEntityType,
)
from .helpers import generate_unique_id, remove_velop_entity_from_registry
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))


@dataclass(frozen=True, kw_only=True)
class LinksysVelopSwitchEntityDescription(
    LinksysVelopEntityDescription, SwitchEntityDescription
):
    """Describes Velop switch entity."""

    name: str = field()
    esa_fn: Callable[..., dict[str, Any]] | None = None
    off_fn: Callable[..., Awaitable[None]]
    on_fn: Callable[..., Awaitable[None]]
    value_fn: Callable[..., bool | None] | None = None


def get_device_internet_access_state(device: DeviceEntity | None) -> bool | None:
    """Get the state of interent access for the device."""

    ret: bool | None = None

    if device is not None:
        blocked_internet_access: dict[str, str] = device.parental_control_schedule.get(
            "blocked_internet_access", {}
        )

        if len(blocked_internet_access.values()) == 0:
            ret = True
        else:
            ret = not all(
                ",".join(hrs) == "00:00-00:00"
                for hrs in blocked_internet_access.values()
            )

    return ret


async def async_set_device_internet_access_state(
    device: DeviceEntity, state: bool
) -> None:
    """Turn off Internet access for the given device."""

    rules_to_apply: dict[str, str | None] = {}
    if state:
        for weekday in Weekdays:
            rules_to_apply[weekday.name.lower()] = None
    else:
        for weekday in Weekdays:
            rules_to_apply[weekday.name.lower()] = str(
                ParentalControl.binary_to_human_readable(
                    ParentalControl.all_paused_schedule().get(weekday.name.lower(), "")
                )
            )

    await device.async_set_parental_control_rules(rules_to_apply)


async def async_set_mesh_guest_wifi_state(mesh: Mesh, state: bool) -> None:
    """Set the state for the guest wi-fi on the Mesh."""

    await mesh.async_set_guest_wifi_state(state)


async def async_set_mesh_homekit_wifi_state(mesh: Mesh, state: bool) -> None:
    """Set the state of Homekit on the Mesh."""

    await mesh.async_set_homekit_state(state)


async def async_set_mesh_parental_control_state(mesh: Mesh, state: bool) -> None:
    """Set the state of Parental Control on the Mesh."""

    await mesh.async_set_parental_control_state(state)


async def async_set_mesh_upnp_state(mesh: Mesh, state: bool) -> None:
    """Set the  UPnP state for the Mesh."""

    cur_settings: MappingProxyType[str, bool] = await mesh.async_get_upnp_state()
    new_settings: dict[str, bool] = {
        "enabled": state,
        "allow_change_settings": cur_settings.get("canUsersConfigure", False),
        "allow_disable_internet": cur_settings.get("canUsersDisableWANAccess", False),
    }
    await mesh.async_set_upnp_settings(**new_settings)


async def async_set_mesh_wps_state(mesh: Mesh, state: bool) -> None:
    """Set the WPS state for the Mesh."""

    await mesh.async_set_wps_state(state)


ENTITIES: Mapping[str, tuple[LinksysVelopSwitchEntityDescription, ...]] = (
    MappingProxyType(
        {
            "guest_wifi_enabled": (
                LinksysVelopSwitchEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    esa_fn=lambda mesh: {
                        f"network {idx}": network
                        for idx, network in enumerate(
                            cast(MeshSnapshot, mesh).guest_wifi_details
                        )
                    },
                    key="guest_wifi_enabled",
                    name="Guest Wi-Fi",
                    off_fn=async_set_mesh_guest_wifi_state,
                    on_fn=async_set_mesh_guest_wifi_state,
                    target_type=EntityType.MESH,
                    translation_key="guest_wifi",
                ),
            ),
            "homekit_enabled": (
                LinksysVelopSwitchEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                    key="homekit_enabled",
                    name="HomeKit Integration",
                    off_fn=async_set_mesh_homekit_wifi_state,
                    on_fn=async_set_mesh_homekit_wifi_state,
                    target_type=EntityType.MESH,
                    translation_key="homekit",
                ),
            ),
            "parental_control_enabled": (
                LinksysVelopSwitchEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    esa_fn=lambda mesh: (
                        {
                            "rules": {
                                cast(DeviceEntity, device)
                                .name.value: cast(DeviceEntity, device)
                                .parental_control_schedule.value
                                for device in cast(MeshSnapshot, mesh).devices
                                if cast(DeviceEntity, device).parental_control_schedule
                            }
                        }
                    ),
                    key="parental_control_enabled",
                    name="Parental Control",
                    off_fn=async_set_mesh_parental_control_state,
                    on_fn=async_set_mesh_parental_control_state,
                    target_type=EntityType.MESH,
                    translation_key="parental_control",
                ),
            ),
            "parental_control_schedule": (
                LinksysVelopSwitchEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    key="",
                    name="Internet Access",
                    translation_key="internet_access",
                    target_type=EntityType.DEVICE,
                    off_fn=async_set_device_internet_access_state,
                    on_fn=async_set_device_internet_access_state,
                    value_fn=get_device_internet_access_state,
                ),
            ),
            "upnp_enabled": (
                LinksysVelopSwitchEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                    key="upnp_enabled",
                    name="UPnP",
                    off_fn=async_set_mesh_upnp_state,
                    on_fn=async_set_mesh_upnp_state,
                    target_type=EntityType.MESH,
                    translation_key="upnp",
                ),
            ),
            "wps_state": (
                LinksysVelopSwitchEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                    key="wps_state",
                    name="WPS",
                    off_fn=async_set_mesh_wps_state,
                    on_fn=async_set_mesh_wps_state,
                    target_type=EntityType.MESH,
                    translation_key="wps",
                ),
            ),
        }
    )
)


class LinksysVelopSwitchEntity(SwitchEntity):
    """Base class representing a button entity."""

    entity_description: LinksysVelopSwitchEntityDescription
    _entity_domain: str = ENTITY_DOMAIN


class LinksysVelopSwitchMultiUseEntity(
    LinksysVelopSwitchEntity, LinksysVelopMultiUseEntity
):
    """Linksys Velop switch that uses the multi use DataUpdateCoordinator."""

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:

        target: TargetEntityType = self._get_target()

        await self.entity_description.on_fn(
            target if not isinstance(target, MeshSnapshot) else self.coordinator.api,
            True,
        )
        await self.coordinator.async_force_refresh(CoordinatorTimers.MESH)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:

        target: TargetEntityType = self._get_target()

        await self.entity_description.off_fn(
            target if not isinstance(target, MeshSnapshot) else self.coordinator.api,
            False,
        )
        await self.coordinator.async_force_refresh(CoordinatorTimers.MESH)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:

        ret: dict[str, Any] | None = None

        if self.entity_description.esa_fn is not None:
            ret = self.entity_description.esa_fn(self._get_target())

        return ret

    @property
    @override
    def is_on(self) -> bool | None:

        ret: bool | None = None

        if self.entity_description.value_fn is None:
            if self.entity_description.key != "":
                ret = getattr(
                    self._get_target(),
                    self.entity_description.key,
                    None,
                )
                if isinstance(ret, MeshAttribute):
                    ret = ret.value
        else:
            ret = self.entity_description.value_fn(self._get_target())

        return ret


type LinksysVelopSwitchCoordinatorEntity = LinksysVelopSwitchMultiUseEntity


def _init_device_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> tuple[LinksysVelopSwitchCoordinatorEntity, ...]:
    """Initialise the entities that target devices.

    :param coordinator: The data update coordinator.
    :return: A tuple of initialised device entities.
    """
    config_entry = coordinator.config_entry
    descriptions = tuple(
        entity
        for attr, entities in ENTITIES.items()
        if hasattr(DeviceEntity, attr)
        for entity in entities
        if entity.target_type is EntityType.DEVICE
    )

    return tuple(
        LinksysVelopSwitchMultiUseEntity(
            entity_context=LinksysVelopEntityContext(unique_id=device_id),
            coordinator=coordinator,
            description=description,
        )
        for device_id in config_entry.options.get(CONF_UI_DEVICES, [])
        for description in descriptions
    )


def _init_mesh_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> tuple[LinksysVelopSwitchCoordinatorEntity, ...]:
    """Initialise the entities that target the mesh.

    :param coordinator: The data update coordinator.
    :return: A tuple of initialised mesh entities.
    """
    config_entry = coordinator.config_entry
    mesh_data = coordinator.data.mesh
    if mesh_data is None:
        return ()

    context = LinksysVelopEntityContext(unique_id=config_entry.entry_id)

    descriptions = tuple(
        entity
        for attr, entities in ENTITIES.items()
        if hasattr(mesh_data, attr)
        for entity in entities
        if entity.target_type is EntityType.MESH
    )

    return tuple(
        LinksysVelopSwitchMultiUseEntity(
            entity_context=context,
            coordinator=coordinator,
            description=description,
        )
        for description in descriptions
    )


def _init_node_entities() -> tuple[LinksysVelopSwitchCoordinatorEntity, ...]:
    """Initialise the entities that target nodes.

    :return: A tuple of initialised node entities.
    """
    return ()


def _remove_stale_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> None:
    """Remove entities that are no longer required.

    :param coordinator: The data update coordinator.
    """
    hass = coordinator.hass
    config_entry = coordinator.config_entry
    mesh_data = coordinator.data.mesh
    if mesh_data is None:
        return

    stale_mesh_descriptions = {
        entity.name
        for attr, entities in ENTITIES.items()
        if not hasattr(mesh_data, attr)
        for entity in entities
        if entity.target_type == EntityType.MESH
    }
    entities_to_remove = {
        generate_unique_id(config_entry.entry_id, description)
        for description in stale_mesh_descriptions
    }

    stale_device_descriptions = {
        entity.name
        for attr, entities in ENTITIES.items()
        if not hasattr(DeviceEntity, attr)
        for entity in entities
        if entity.target_type == EntityType.DEVICE
    }
    entities_to_remove.update(
        generate_unique_id(ui_device, description)
        for ui_device in config_entry.options.get(CONF_UI_DEVICES, [])
        for description in stale_device_descriptions
    )

    for entity_unique_id in entities_to_remove:
        remove_velop_entity_from_registry(
            hass, config_entry.entry_id, entity_unique_id, ENTITY_DOMAIN
        )


def create_static_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the mesh and device entities.

    :param coordinator: The data update coordinator.
    :param async_add_entities: Callback to add entities to Home Assistant.
    """
    entities_to_add = _init_device_entities(coordinator) + _init_mesh_entities(
        coordinator
    )
    if entities_to_add:
        async_add_entities(entities_to_add)


def create_node_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the node entities.

    This is handled separately as new nodes may be added to the mesh whilst the integration is running.

    :param coordinator: The data update coordinator.
    :param async_add_entities: Callback to add entities to Home Assistant.
    """
    entities_to_add = _init_node_entities()
    if entities_to_add:
        async_add_entities(entities_to_add)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Initialise a switch.

    :param hass: The Home Assistant instance.
    :param config_entry: The configuration entry for the device.
    :param async_add_entities: Callback to add entities to Home Assistant.
    """
    coordinator = config_entry.runtime_data.coordinator

    _remove_stale_entities(coordinator)
    create_static_entities(coordinator, async_add_entities)
    create_node_entities(coordinator, async_add_entities)

    config_entry.async_on_unload(
        coordinator.add_listener_for_timer_type(
            CoordinatorTimers.MESH,
            lambda: create_node_entities(coordinator, async_add_entities),
        )
    )
