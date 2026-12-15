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
    EntityPlan,
    EntityType,
    LinksysVelopEntityContext,
    LinksysVelopEntityDescription,
    LinksysVelopMultiUseEntity,
    TargetEntityType,
    build_entity_plan,
    combine_entity_plans,
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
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


def _plan_static_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> EntityPlan[LinksysVelopSwitchEntityDescription]:
    """Plan mesh and device switches.

    :param coordinator: The data update coordinator.
    :returns: The switches to create and remove.
    """
    config = coordinator.config_entry
    mesh = coordinator.data.mesh
    plans = [
        build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=device_id,
            scope=EntityType.DEVICE,
            descriptions=ENTITIES,
            is_supported=lambda attr: hasattr(DeviceEntity, attr),
            can_create=lambda description: True,
        )
        for device_id in config.options.get(CONF_UI_DEVICES, [])
    ]
    if mesh is not None:
        plans.append(
            build_entity_plan(
                platform=ENTITY_DOMAIN,
                target_id=config.entry_id,
                scope=EntityType.MESH,
                descriptions=ENTITIES,
                is_supported=lambda attr: hasattr(mesh, attr),
                can_create=lambda description: True,
            )
        )
    plan = combine_entity_plans(*plans, platform=ENTITY_DOMAIN)
    if mesh is None:
        plan.remove.clear()
    return plan


def _create_planned_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    plan: EntityPlan[LinksysVelopSwitchEntityDescription],
) -> tuple[LinksysVelopSwitchCoordinatorEntity, ...]:
    """Create switches from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The switches to create.
    :returns: The planned switches.
    """
    return tuple(
        LinksysVelopSwitchMultiUseEntity(
            entity_context=LinksysVelopEntityContext(unique_id=target_id),
            coordinator=coordinator,
            description=description,
        )
        for target_id, description in plan.create
    )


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
    setup_entity_platform(
        config_entry,
        async_add_entities,
        planned=PlannedEntityPlatform(
            platform=ENTITY_DOMAIN,
            plan_static_entities=_plan_static_entities,
            create_entities=_create_planned_entities,
        ),
    )
