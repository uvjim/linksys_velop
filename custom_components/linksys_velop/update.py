"""Update entities for Linksys Velop."""

# region #-- imports --#
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, cast, override

from homeassistant.components.update import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyvelop.mesh import FirmwareUpdatePolicy
from pyvelop.mesh_entity import NodeEntity

from . import LinksysVelopConfigEntry
from .coordinator import LinksysVelopDataUpdateCoordinatorMultiUse
from .entities import (
    EntityPlan,
    EntityType,
    LinksysVelopEntityContext,
    LinksysVelopEntityDescription,
    LinksysVelopMultiUseEntity,
    TargetEntityType,
    build_entity_plan,
    combine_entity_plans,
    get_node_picture,
    should_create_entity,
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))


@dataclass(frozen=True, kw_only=True)
class LinksysVelopUpdateEntityDescription(
    LinksysVelopEntityDescription, UpdateEntityDescription
):
    """Describes Velop update entity."""

    name: str = field()
    pic_fn: (
        Callable[
            [LinksysVelopDataUpdateCoordinatorMultiUse, TargetEntityType], str | None
        ]
        | None
    ) = None


ENTITIES: Mapping[str, tuple[LinksysVelopUpdateEntityDescription, ...]] = (
    MappingProxyType(
        {
            "firmware": (
                LinksysVelopUpdateEntityDescription(
                    device_class=UpdateDeviceClass.FIRMWARE,
                    key="",
                    name="Update",
                    pic_fn=get_node_picture,
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="update",
                ),
            ),
        }
    )
)


class LinksysVelopUpdateMultiUseEntity(LinksysVelopMultiUseEntity, UpdateEntity):
    """Linksys Velop update entity."""

    entity_description: LinksysVelopUpdateEntityDescription
    _entity_domain: str = ENTITY_DOMAIN

    @property
    @override
    def auto_update(self) -> bool:

        mesh_data = self.coordinator.data.mesh
        if mesh_data is None:
            return False

        ret: bool = False
        ret = mesh_data.firmware_update_setting != FirmwareUpdatePolicy.MANUAL

        return ret

    @property
    @override
    def entity_picture(self) -> str | None:

        ret: str | None = None

        if self.entity_description.pic_fn is not None:
            ret = self.entity_description.pic_fn(self.coordinator, self._get_target())

        return ret

    @property
    @override
    def installed_version(self) -> str | None:

        ret: str | None = cast(NodeEntity, self._get_target()).firmware.get("version")

        return ret

    @property
    @override
    def latest_version(self) -> str | None:

        ret: str | None = cast(NodeEntity, self._get_target()).firmware.get(
            "latest_version"
        )

        return ret


type LinksysVelopUpdateCoordinatorEntity = LinksysVelopUpdateMultiUseEntity


def _has_capability(capabilities: tuple[Mapping[str, Any], ...], name: str) -> bool:
    """Determine of the mesh has a spevcified capability.

    :param capabilities: Capabilities as returned from the mesh.
    :returns: `True` if the capability is available, `False` otherwise.
    """

    found: Mapping[str, Any] | None = next(
        (
            cap
            for cap in capabilities
            if cap.get("key", "") == name and cap.get("is_valid", False) is not False
        ),
        None,
    )

    return bool(found)


def _plan_static_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> EntityPlan[LinksysVelopUpdateEntityDescription]:
    """Plan static update entities.

    :param coordinator: The data update coordinator.
    :returns: An empty plan, as updates are node entities.
    """
    return EntityPlan(platform=ENTITY_DOMAIN)


def _plan_node_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    node_ids: set[str],
) -> EntityPlan[LinksysVelopUpdateEntityDescription]:
    """Plan node firmware update entities.

    :param coordinator: The data update coordinator.
    :param node_ids: The node IDs to plan.
    :returns: The firmware updates to create and remove.
    """
    mesh_data = coordinator.data.mesh
    if mesh_data is None:
        return EntityPlan(platform=ENTITY_DOMAIN)

    nodes = {
        node.unique_id.value: node for node in mesh_data.nodes if node.unique_id.value
    }
    plans = (
        build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=node_id,
            scope=EntityType.NODE,
            descriptions=ENTITIES,
            is_supported=lambda attr: hasattr(NodeEntity, attr),
            can_create=lambda description, node=node: should_create_entity(
                description, node
            ),
        )
        for node_id, node in nodes.items()
        if node_id in node_ids
    )
    return combine_entity_plans(*plans, platform=ENTITY_DOMAIN)


def _create_planned_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    plan: EntityPlan[LinksysVelopUpdateEntityDescription],
) -> tuple[LinksysVelopUpdateCoordinatorEntity, ...]:
    """Create update entities from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The updates to create.
    :returns: The planned updates.
    """
    return tuple(
        LinksysVelopUpdateMultiUseEntity(
            entity_context=LinksysVelopEntityContext(unique_id=node_id),
            coordinator=coordinator,
            description=description,
        )
        for node_id, description in plan.create
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Initialise the update entities for a Linksys Velop device.

    :param hass: The Home Assistant instance.
    :param config_entry: The configuration entry for this device.
    :param async_add_entities: The callback to add entities to the system.
    """

    setup_entity_platform(
        config_entry,
        async_add_entities,
        planned=PlannedEntityPlatform(
            platform=ENTITY_DOMAIN,
            plan_static_entities=_plan_static_entities,
            plan_node_entities=_plan_node_entities,
            create_entities=_create_planned_entities,
        ),
    )
