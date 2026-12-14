"""Base classes, functions and types for entities."""

# region #-- imports --#
import logging
from collections.abc import Callable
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
    CONF_UI_PLACEHOLDER_DEVICE_ID,
    DEF_PLACEHOLDER_DEVICE_NAME,
    DOMAIN,
    PYVELOP_AUTHOR,
    PYVELOP_NAME,
    PYVELOP_VERSION,
    SIGNAL_UI_PLACEHOLDER_DEVICE_UPDATE,
)
from .coordinator import (
    LinksysVelopDataUpdateCoordinatorMultiUse,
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


class LinksysVelopMultiUseEntity(
    CoordinatorEntity[LinksysVelopDataUpdateCoordinatorMultiUse]
):
    """Representation of a Linksys Velop entity that uses the multi use DataUpdateCoordinator."""

    entity_description: LinksysVelopEntityDescription
    _attr_has_entity_name: bool = True
    _entity_domain: str

    def __init__(
        self,
        *,
        coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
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

    def _get_target(self) -> TargetEntityType | None:
        """Retrieve the target mesh entity for the current entity.

        :returns: The target mesh entity if found, otherwise None.
        """
        mesh = self.coordinator.data.mesh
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
            if not velop_id:
                return mesh

            return next(
                (
                    d
                    for d in self.coordinator.data.device_tracker
                    if d.unique_id.value == velop_id
                ),
                None,
            )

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


def has_wireless_device_adapter(target: TargetEntityType) -> bool:
    if not isinstance(target, DeviceEntity):
        return False

    adapter = next(iter(target.adapter_info.value), None)
    return adapter is not None and adapter.type == ConnectionType.WIRELESS


def has_wireless_backhaul(target: TargetEntityType) -> bool:
    return (
        isinstance(target, NodeEntity)
        and hasattr(target, "backhaul")
        and target.backhaul.value is not None
        and target.backhaul.connection != ConnectionType.WIRED
    )


def is_secondary_node(target: TargetEntityType) -> bool:
    return isinstance(target, NodeEntity) and target.type == NodeType.SECONDARY


def is_secondary_node_with_backhaul(target: TargetEntityType) -> bool:
    return is_secondary_node(target) and hasattr(target, "backhaul")


def is_secondary_node_with_potentially_wireless_backhaul(
    target: TargetEntityType,
) -> bool:
    return is_secondary_node_with_backhaul(target) and has_wireless_backhaul(target)


def should_create_entity(
    description: LinksysVelopEntityDescription,
    target: TargetEntityType,
) -> bool:
    return target is not None and (
        description.create_predicate is None or description.create_predicate(target)
    )
