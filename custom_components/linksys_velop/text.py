"""Text entities for Linksys Velop."""

# region #-- imports --#
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import override

from homeassistant.components.text import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.text import TextEntity, TextEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyvelop.mesh_attribute import MeshAttribute
from pyvelop.mesh_entity import DeviceEntity

from .const import CONF_UI_DEVICES
from .coordinator import (
    CoordinatorTimers,
    LinksysVelopConfigEntry,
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
class LinksysVelopTextEntityDescription(
    LinksysVelopEntityDescription, TextEntityDescription
):
    """Describes Velop text entity."""

    name: str = field()


ENTITIES: Mapping[str, tuple[LinksysVelopTextEntityDescription, ...]] = (
    MappingProxyType(
        {
            "name": (
                LinksysVelopTextEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    key="name",
                    name="Name",
                    target_type=EntityType.DEVICE,
                    translation_key="name",
                ),
            )
        }
    )
)


class LinksysVelopTextEntity(TextEntity):
    """Base class representing a text entity."""

    entity_description: LinksysVelopTextEntityDescription
    _entity_domain: str = ENTITY_DOMAIN
    _attr_native_min: int = 1


class LinksysVelopTextMultiUseEntity(
    LinksysVelopTextEntity, LinksysVelopMultiUseEntity
):
    """Linksys Velop text entity that uses multi use LinksysVelopDataUpdateCoordinatorMultiUse."""

    @override
    async def async_set_value(self, value: str) -> None:

        device: TargetEntityType = self._get_target()
        if isinstance(device, DeviceEntity):
            await device.async_rename(value)
            await self.coordinator.async_force_refresh(CoordinatorTimers.MESH)

    @property
    @override
    def native_value(self) -> str | None:

        ret: str | None = None

        if self.entity_description.key:
            ret = getattr(
                self._get_target(),
                self.entity_description.key,
                None,
            )
            if isinstance(ret, MeshAttribute):
                ret = ret.value

        return ret


type LinksysVelopTextCoordinatorEntity = LinksysVelopTextMultiUseEntity


def _plan_static_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> EntityPlan[LinksysVelopTextEntityDescription]:
    """Plan device text entities.

    :param coordinator: The data update coordinator.
    :returns: The text entities to create and remove.
    """
    plans = (
        build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=device_id,
            scope=EntityType.DEVICE,
            descriptions=ENTITIES,
            is_supported=lambda attr: hasattr(DeviceEntity, attr),
            can_create=lambda description: True,
        )
        for device_id in coordinator.config_entry.options.get(CONF_UI_DEVICES, [])
    )
    plan = combine_entity_plans(*plans, platform=ENTITY_DOMAIN)
    if coordinator.data.mesh is None:
        plan.remove.clear()
    return plan


def _create_planned_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    plan: EntityPlan[LinksysVelopTextEntityDescription],
) -> tuple[LinksysVelopTextCoordinatorEntity, ...]:
    """Create text entities from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The text entities to create.
    :returns: The planned text entities.
    """
    return tuple(
        LinksysVelopTextMultiUseEntity(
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
    """Initialise the integration entry.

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
