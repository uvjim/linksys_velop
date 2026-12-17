"""Base classes, functions and types for entities."""

# region #-- imports --#
import logging
from abc import abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, auto
from typing import Any, override

from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceEntryType,
    DeviceInfo,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
)
from pyvelop.mesh import MeshSnapshot
from pyvelop.mesh_entity import ConnectionType, DeviceEntity, NodeEntity, NodeType

from .const import (
    CONF_DEVICE_TRACKERS,
    CONF_NODE_IMAGES,
    CONF_UI_PLACEHOLDER_DEVICE_ID,
    DEF_PLACEHOLDER_DEVICE_NAME,
    DOMAIN,
    PYVELOP_AUTHOR,
    PYVELOP_NAME,
    PYVELOP_VERSION,
    SIGNAL_UI_PLACEHOLDER_DEVICE_UPDATE,
)
from .coordinator import (
    LinksysVelopDataUpdateCoordinator,
    LinksysVelopDeviceTrackerDataUpdateCoordinator,
    LinksysVelopGeneralDataUpdateCoordinator,
)
from .helpers import generate_unique_id
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))

TargetEntityType = MeshSnapshot | DeviceEntity | NodeEntity | None


class EntityType(StrEnum):
    """Possible entity types."""

    DEVICE = auto()
    MESH = auto()
    NODE = auto()


@dataclass
class EntityPlan[DescriptionT: LinksysVelopEntityDescription]:
    """Describe the entities to create and remove for a platform."""

    platform: str
    create: list[tuple[str, DescriptionT]] = field(default_factory=list)
    remove: set[str] = field(default_factory=set)


@dataclass(frozen=True, kw_only=True)
class LinksysVelopEntityContext:
    """Representation of details for the context of the entity type."""

    data: dict[str, Any] = field(default_factory=dict)
    unique_id: str


@dataclass(frozen=True, kw_only=True)
class LinksysVelopEntityDescription(EntityDescription):
    """Describes Velop switch entity."""

    availability_fn: Callable[[TargetEntityType], bool] | None = None
    create_predicate: Callable[[TargetEntityType], bool] | None = None
    name: str = field()
    requires_device_online: bool = False
    requires_wireless_device: bool = False
    target_type: EntityType


class LinksysVelopBaseCoordinatorEntity[T: LinksysVelopDataUpdateCoordinator](
    CoordinatorEntity[T]
):
    """Representation of the base required for a Linksys Velop entity."""

    entity_context: LinksysVelopEntityContext
    entity_description: LinksysVelopEntityDescription
    _attr_has_entity_name: bool = True

    def __repr__(self) -> str:

        return f"{self.__class__.__name__}: {self.entity_context.unique_id} : { self.entity_description.name }"

    def _build_device_info(self) -> DeviceInfo | None:
        """Construct the DeviceInfo object based on target type.

        :returns: A configured DeviceInfo object or None if no info is available.
        """
        mac: str | None = None
        tracked_device_id: str | None = None
        target_type = self.entity_description.target_type

        if target_type == EntityType.MESH:
            device_info = {
                "configuration_url": f"http://{self.coordinator.api.connected_node}",
                "entry_type": DeviceEntryType.SERVICE,
                "identifiers": {(DOMAIN, self.entity_context.unique_id)},
                "manufacturer": PYVELOP_AUTHOR,
                "model": f"{PYVELOP_NAME} ({PYVELOP_VERSION})",
                "name": "Mesh",
                "sw_version": "",
            }
        elif target_type in (EntityType.DEVICE, EntityType.NODE):
            target = self._get_target()
            placeholder_id = self.coordinator.config_entry.data.get(
                CONF_UI_PLACEHOLDER_DEVICE_ID
            )
            is_placeholder = self.entity_context.unique_id == placeholder_id
            if isinstance(target, DeviceEntity) or target is None:
                if target is not None:
                    tracked_device_id = target.unique_id.value
                    mac = next(
                        (
                            adi.mac
                            for adi in target.adapter_info.value
                            if target.adapter_info.value is not None
                        ),
                        None,
                    )
                device_info = {
                    "identifiers": {(DOMAIN, str(self.entity_context.unique_id))},
                    "manufacturer": (
                        str(target.manufacturer)
                        if target and target.manufacturer and not is_placeholder
                        else None
                    ),
                    "model": (
                        str(target.model)
                        if target and target.model and not is_placeholder
                        else None
                    ),
                    "name": (
                        str(target.name)
                        if target and not is_placeholder
                        else DEF_PLACEHOLDER_DEVICE_NAME
                    ),
                }
            elif isinstance(target, NodeEntity) and target.serial is not None:
                mac = next(
                    (
                        adi.mac
                        for adi in target.adapter_info.value
                        if target.adapter_info.value is not None and adi.primary
                    ),
                    None,
                )
                device_info = {
                    "hw_version": str(target.hardware_version),
                    "identifiers": {(DOMAIN, str(target.serial))},
                    "model": str(target.model),
                    "name": str(target.name),
                    "manufacturer": str(target.manufacturer),
                    "serial_number": str(target.serial),
                    "sw_version": target.firmware.get("version", ""),
                }

                if target.type == NodeType.PRIMARY:
                    device_info["configuration_url"] = (
                        f"http://{self.coordinator.api.connected_node}"
                    )
                elif target.type == NodeType.SECONDARY and target.adapter_info:
                    adapter_main = next(
                        (adi for adi in target.adapter_info if adi.primary), None
                    )
                    if adapter_main and adapter_main.ip:
                        device_info["configuration_url"] = (
                            f"http://{adapter_main.ip}/ca"
                        )
            else:
                return None
        else:
            return None

        # A tracker MAC is already connected to the Mesh device. Avoid giving
        # an overlapping UI device the same registry identity while its repair
        # is pending.
        tracker_ids = self.coordinator.config_entry.options.get(
            CONF_DEVICE_TRACKERS, []
        )
        has_tracker_ui_device_conflict = target_type == EntityType.DEVICE and (
            self.entity_context.unique_id in tracker_ids
            or tracked_device_id in tracker_ids
        )

        # add MAC connections
        if mac is not None and not has_tracker_ui_device_conflict:
            device_info["connections"] = {(CONNECTION_NETWORK_MAC, mac)}

        return DeviceInfo(**device_info)

    @abstractmethod
    def _get_target(self) -> TargetEntityType:
        """Retrieve the target mesh entity for the current entity.

        :returns: The target mesh entity if found, otherwise None.
        """

    @property
    @override
    def available(self) -> bool:
        # if the coordinator's latest update failed, this entity is unavailable
        if not super().available:
            return False

        target: TargetEntityType = self._get_target()

        if not isinstance(target, (DeviceEntity, NodeEntity)):
            return True

        # some values are only reliable when the target is online
        if self.entity_description.requires_device_online and not target.status.value:
            return False

        # some values only apply to wireless targets
        if self.entity_description.requires_wireless_device:
            if isinstance(target, NodeEntity):
                backhaul = target.backhaul.value
                is_wireless = (
                    backhaul is not None
                    and backhaul.connection == ConnectionType.WIRELESS
                )
            else:  # DeviceEntity
                adapters = target.adapter_info.value
                adapter = next(iter(adapters), None)
                is_wireless = (
                    adapter is not None and adapter.type == ConnectionType.WIRELESS
                )

            if not is_wireless:
                return False

        # apply any extra availability rule defined for this entity
        availability_fn = self.entity_description.availability_fn
        return availability_fn is None or availability_fn(target)


class LinksysVelopDeviceTrackerCoordinatorEntity(
    LinksysVelopBaseCoordinatorEntity[LinksysVelopDeviceTrackerDataUpdateCoordinator],
):
    """Representation of a Linksys Velop entity that uses the device tracker DataUpdateCoordinator."""

    def __init__(
        self,
        *,
        coordinator: LinksysVelopDeviceTrackerDataUpdateCoordinator,
        description: LinksysVelopEntityDescription,
        entity_context: LinksysVelopEntityContext,
    ) -> None:
        """Initialise entity.

        :param coordinator: The data coordinator for.
        :param description: The entity description defining the entity's properties.
        :param entity_context: The context providing unique identifiers and metadata.
        """
        super().__init__(coordinator)

        self.entity_context = entity_context
        if description is not None:
            self.entity_description = description

        self._attr_device_info = self._build_device_info()

    def _get_target(self) -> TargetEntityType:

        devices = self.coordinator.data
        if devices is None:
            return None

        velop_id = self.entity_context.data.get("velop", {}).get("id")
        return next(
            (d for d in devices if d.unique_id.value == velop_id),
            None,
        )


class LinksysVelopGeneralCoordinatorEntity(
    LinksysVelopBaseCoordinatorEntity[LinksysVelopGeneralDataUpdateCoordinator]
):
    """Representation of a Linksys Velop entity that uses the multi use DataUpdateCoordinator."""

    _entity_domain: str

    def __init__(
        self,
        *,
        coordinator: LinksysVelopGeneralDataUpdateCoordinator,
        description: LinksysVelopEntityDescription,
        entity_context: LinksysVelopEntityContext,
    ) -> None:
        """Initialise entity.

        :param coordinator: The data coordinator for.
        :param description: The entity description defining the entity's properties.
        :param entity_context: The context providing unique identifiers and metadata.
        """
        super().__init__(coordinator)

        self.entity_context = entity_context
        if description is not None:
            self.entity_description = description

        self._attr_unique_id = generate_unique_id(
            self.entity_context.unique_id, self.entity_description.name
        )

        self._attr_device_info = self._build_device_info()

    def _get_target(self) -> TargetEntityType:

        mesh = self.coordinator.data
        if mesh is None:
            return None

        target_type = self.entity_description.target_type
        velop_id = self.entity_context.data.get("velop", {}).get("id")

        if target_type in (EntityType.DEVICE, EntityType.NODE):
            placeholder_id = self.coordinator.config_entry.data.get(
                CONF_UI_PLACEHOLDER_DEVICE_ID
            )
            unique_id = (
                self.entity_context.unique_id
                if self.entity_context.unique_id != placeholder_id
                else velop_id
            )

            if not unique_id:
                return None

            # search devices first, then nodes
            return next(
                (d for d in mesh.devices if d.unique_id.value == unique_id),
                next((n for n in mesh.nodes if n.unique_id.value == unique_id), None),
            )

        if target_type == EntityType.MESH:
            return mesh

        return None

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # region #-- create signal for updating the placeholder device --#
        if self.entity_context.unique_id == self.coordinator.config_entry.data.get(
            CONF_UI_PLACEHOLDER_DEVICE_ID
        ):
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    SIGNAL_UI_PLACEHOLDER_DEVICE_UPDATE,
                    self._handle_placeholder_device_update,
                )
            )
        # endregion

    def _handle_placeholder_device_update(self, velop_id: str | None) -> None:
        """Update the placeholder device context data.

        :param velop_id: unique ID of the device as provided by the mesh.
        """

        self.entity_context.data.update({"velop": {"id": velop_id}})


def build_entity_plan[DescriptionT: LinksysVelopEntityDescription](
    *,
    platform: str,
    target_id: str,
    scope: EntityType,
    descriptions: Mapping[str, tuple[DescriptionT, ...]],
    is_supported: Callable[[str], bool],
    can_create: Callable[[DescriptionT], bool],
) -> EntityPlan[DescriptionT]:
    """Plan entities for one mesh, device or node.

    :param platform: The platform the planned entities belong to.
    :param target_id: The ID of the mesh, device or node.
    :param scope: The kind of target being planned.
    :param descriptions: Entity descriptions grouped by attribute or capability.
    :param is_supported: Check whether an attribute or capability is supported.
    :param can_create: Check whether a supported entity should be created.
    :returns: The entities to create and unique IDs to remove.
    """
    plan = EntityPlan[DescriptionT](platform=platform)

    for key, candidates in descriptions.items():
        scoped = [desc for desc in candidates if desc.target_type is scope]
        if not scoped:
            continue

        supported = is_supported(key)

        for description in scoped:
            if supported and can_create(description):
                plan.create.append((target_id, description))
            else:
                plan.remove.add(generate_unique_id(target_id, description.name))

    return plan


def combine_entity_plans[DescriptionT: LinksysVelopEntityDescription](
    *plans: EntityPlan[DescriptionT],
    platform: str,
) -> EntityPlan[DescriptionT]:
    """Combine plans for one platform.

    :param plans: The plans to combine.
    :param platform: The platform the plans must belong to.
    :returns: A new combined plan.
    :raises ValueError: If a plan belongs to another platform.
    """
    combined = EntityPlan[DescriptionT](platform=platform)

    for plan in plans:
        if plan.platform != platform:
            raise ValueError(f"Expected {platform} plan, got {plan.platform}")

        combined.create.extend(plan.create)
        combined.remove.update(plan.remove)

    return combined


def get_node_picture(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator, target: TargetEntityType
) -> str | None:
    """Retrieve the path to the icon to show for a node.

    :param coordinator: The data update coordinator.
    :param target: The mesh entity to retrieve the icon for.
    :returns: The path to the icon, or None if unavailable.
    """
    if not isinstance(target, NodeEntity):
        return None

    prefix: str = coordinator.config_entry.options.get(CONF_NODE_IMAGES, "")
    if not prefix:
        return None

    return f"{prefix.rstrip('/').strip()}/{target.model}.png"


def has_wireless_device_adapter(target: TargetEntityType) -> bool:
    """Check whether the target device has a wireless adapter.

    :param target: The mesh entity to check.
    :return: ``True`` if the target has a wireless adapter, otherwise ``False``.
    """
    if not isinstance(target, DeviceEntity):
        return False

    adapter = next(iter(target.adapter_info.value), None)
    return adapter is not None and adapter.type == ConnectionType.WIRELESS


def has_wireless_backhaul(target: TargetEntityType) -> bool:
    """Check whether the target node uses a wireless backhaul connection.

    :param target: The mesh entity to check.
    :return: ``True`` if the target is a node with a wireless backhaul, otherwise ``False``.
    """
    return (
        isinstance(target, NodeEntity)
        and hasattr(target, "backhaul")
        and target.backhaul.value is not None
        and target.backhaul.connection != ConnectionType.WIRED
    )


def is_secondary_node(target: TargetEntityType) -> bool:
    """Check whether the target is a secondary node.

    :param target: The mesh entity to check.
    :return: ``True`` if the target is a secondary node, otherwise ``False``.
    """
    return isinstance(target, NodeEntity) and target.type == NodeType.SECONDARY


def is_secondary_node_with_backhaul(target: TargetEntityType) -> bool:
    """Check whether the target is a secondary node with backhaul information.

    :param target: The mesh entity to check.
    :return: ``True`` if the target is a secondary node with a backhaul, otherwise ``False``.
    """
    return is_secondary_node(target) and hasattr(target, "backhaul")


def is_secondary_node_with_potentially_wireless_backhaul(
    target: TargetEntityType,
) -> bool:
    """Check whether the target is a secondary node with a potentially wireless backhaul.

    :param target: The mesh entity to check.
    :return: ``True`` if the backhaul could be wireless, otherwise ``False``.
    """
    return is_secondary_node_with_backhaul(target) and has_wireless_backhaul(target)


def should_create_entity(
    description: LinksysVelopEntityDescription,
    target: TargetEntityType,
) -> bool:
    """Check whether an entity description applies to the target.

    :param description: The entity description to evaluate.
    :param target: The mesh entity for which the entity may be created.
    :return: ``True`` if the target is valid and the description's predicate allows creation, otherwise ``False``.
    """
    return target is not None and (
        description.create_predicate is None or description.create_predicate(target)
    )
