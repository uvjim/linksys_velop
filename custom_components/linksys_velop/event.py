"""Event entities for the Linksys Velop."""

# region #-- imports --#
import logging
from dataclasses import dataclass, field
from typing import Any

from homeassistant.components.event import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.event import EventEntity, EventEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyvelop.mesh_attribute import MeshAttribute
from pyvelop.mesh_entity import DeviceEntity, NodeEntity

from .const import DOMAIN, EventSubTypes
from .coordinator import (
    LinksysVelopConfigEntry,
    LinksysVelopDataUpdateCoordinatorMultiUse,
)
from .entities import (
    EntityPlan,
    EntityType,
    LinksysVelopEntityContext,
    LinksysVelopEntityDescription,
    LinksysVelopMultiUseEntity,
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))


@dataclass(frozen=True, kw_only=True)
class LinksysVelopEventEntityDescription(
    LinksysVelopEntityDescription, EventEntityDescription
):
    """Describes Velop event entity."""

    name: str = field()


def _build_event_properties(
    properties: list[str], obj: DeviceEntity | NodeEntity
) -> dict[str, Any]:
    """Create the required properties for the event."""

    props: dict[str, Any] = {}
    for prop in properties:
        attr = getattr(obj, prop, None)
        if isinstance(attr, MeshAttribute):
            attr = attr.to_dict(include_audit=False)
        props[prop] = attr

    return {"data": props}


class LinksysVelopEventEntity(EventEntity):
    """Base class representing an event entity."""

    entity_description: LinksysVelopEventEntityDescription
    _entity_domain: str = ENTITY_DOMAIN


class LinksysVelopEventMultiUseEntity(
    LinksysVelopEventEntity, LinksysVelopMultiUseEntity
):
    """Representation of the event entity."""

    async def _async_process_event_new_device_found(self, device: DeviceEntity) -> None:
        """Respond to a new device beig found."""

        event_properties: list[str] = [
            "adapter_info",
            "description",
            "manufacturer",
            "model",
            "name",
            "operating_system",
            "parent_name",
            "serial",
            "status",
            "unique_id",
        ]

        event_attributes: dict[str, Any] = _build_event_properties(
            event_properties, device
        )
        self._trigger_event(EventSubTypes.NEW_DEVICE_FOUND.value, event_attributes)
        self.async_write_ha_state()

    async def _async_process_event_new_node_found(self, node: NodeEntity) -> None:
        """Respond to a new node being found."""

        event_properties: list[str] = [
            "backhaul",
            "adapter_info",
            "model",
            "name",
            "parent_name",
            "serial",
            "status",
            "unique_id",
        ]

        event_attributes: dict[str, Any] = _build_event_properties(
            event_properties, node
        )
        self._trigger_event(EventSubTypes.NEW_NODE_FOUND.value, event_attributes)
        self.async_write_ha_state()

    async def _async_process_event_mesh_rebooted(self) -> None:
        """Process the mesh rebooted event."""

        self._trigger_event(EventSubTypes.MESH_REBOOTED)
        self.async_write_ha_state()

    async def _async_process_event_mesh_rebooting(self) -> None:
        """Process the mesh rebooting event."""

        self._trigger_event(EventSubTypes.MESH_REBOOTING)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Initialise necessary listeners."""

        await super().async_added_to_hass()
        for event in self.event_types:
            func_name: str = f"_async_process_event_{event}"
            if not hasattr(self, func_name):
                _LOGGER.warning("no event processor for event %s", func_name)
                continue

            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    f"{DOMAIN}_{event}",
                    getattr(self, func_name),
                )
            )


type LinksysVelopEventCoordinatorEntity = LinksysVelopEventMultiUseEntity


def _plan_static_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> EntityPlan[LinksysVelopEventEntityDescription]:
    """Plan the mesh event entity.

    :param coordinator: The data update coordinator.
    :returns: The event entity to create.
    """
    return EntityPlan(
        platform=ENTITY_DOMAIN,
        create=[
            (
                coordinator.config_entry.entry_id,
                LinksysVelopEventEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    event_types=[event.value for event in EventSubTypes],
                    has_entity_name=True,
                    key="",
                    name="Events",
                    target_type=EntityType.MESH,
                    translation_key="mesh_events",
                ),
            )
        ],
    )


def _create_planned_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    plan: EntityPlan[LinksysVelopEventEntityDescription],
) -> tuple[LinksysVelopEventCoordinatorEntity, ...]:
    """Create event entities from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The event entities to create.
    :returns: The planned event entities.
    """
    return tuple(
        LinksysVelopEventMultiUseEntity(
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
    """Initialise an event entity.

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
