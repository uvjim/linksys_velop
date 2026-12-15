"""Sensor entities for Linksys Velop."""

# region #-- imports --#
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, cast, override

from homeassistant.components.binary_sensor import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyvelop.mesh import MeshSnapshot
from pyvelop.mesh_attribute import MeshAttribute
from pyvelop.mesh_entity import AdapterInfo, DeviceEntity, NodeAdapterInfo, NodeEntity

from .const import CONF_UI_DEVICES, CONF_UI_PLACEHOLDER_DEVICE_ID
from .coordinator import (
    BlockingTasks,
    LinksysVelopConfigEntry,
    LinksysVelopDataUpdateCoordinatorMultiUse,
)
from .entities import (
    EntityPlan,
    EntityType,
    LinksysVelopEntityContext,
    LinksysVelopEntityDescription,
    LinksysVelopMultiUseEntity,
    build_entity_plan,
    combine_entity_plans,
    has_wireless_device_adapter,
    should_create_entity,
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
from .helpers import generate_unique_id
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))
CAP_CHANNEL_SCAN: str = "START_CHANNEL_SCAN"


@dataclass(frozen=True, kw_only=True)
class LinksysVelopBinarySensorEntityDescription(
    LinksysVelopEntityDescription, BinarySensorEntityDescription
):
    """Describes Velop binary sensor entity."""

    name: str = field()
    esa_fn: Callable[..., dict[str, Any] | None] | None = None
    value_fn: Callable[..., bool | None] | None = None


def get_device_adapter_info(device: DeviceEntity, key: str) -> Any:
    """Retrieve the give details about a device adapter."""

    ret: Any = None
    adi: AdapterInfo | None = next(iter(device.adapter_info), None)
    if adi is not None:
        ret = getattr(adi, key, None)

    return ret


def has_capability(capabilities: tuple[Mapping[str, Any], ...], name: str) -> bool:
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


def status_extra_attributes(n: NodeEntity) -> dict[str, Any] | None:
    """Return the extra attributes for the Status binary sensor."""

    ret: dict[str, Any] | None = None

    primary_adapter: NodeAdapterInfo | None
    if (
        primary_adapter := next((adi for adi in n.adapter_info if adi.primary), None)
    ) is not None:
        ret = primary_adapter.to_dict()
        del ret["primary"]

    return ret


ENTITIES: Mapping[str, tuple[LinksysVelopBinarySensorEntityDescription, ...]] = (
    MappingProxyType(
        {
            "adapter_info": (
                LinksysVelopBinarySensorEntityDescription(
                    create_predicate=has_wireless_device_adapter,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Guest Network",
                    requires_device_online=True,
                    requires_wireless_device=True,
                    target_type=EntityType.DEVICE,
                    translation_key="guest_network",
                    value_fn=lambda device: (
                        get_device_adapter_info(device, "guest_network")
                        if device is not None
                        else None
                    ),
                ),
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Reserved IP",
                    requires_device_online=True,
                    target_type=EntityType.DEVICE,
                    translation_key="reserved_ip",
                    value_fn=lambda device: (
                        get_device_adapter_info(device, "reservation")
                        if device is not None
                        else None
                    ),
                ),
            ),
            "client_steering_enabled": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="client_steering_enabled",
                    name="Client Steering",
                    target_type=EntityType.MESH,
                    translation_key="client_steering",
                ),
            ),
            "dhcp_enabled": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="dhcp_enabled",
                    name="DHCP Server",
                    target_type=EntityType.MESH,
                    translation_key="dhcp_server",
                ),
            ),
            "express_forwarding_enabled": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="express_forwarding_enabled",
                    name="Express Forwarding",
                    target_type=EntityType.MESH,
                    translation_key="express_forwarding",
                ),
            ),
            "homekit_paired": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="homekit_paired",
                    name="HomeKit Integration Paired",
                    target_type=EntityType.MESH,
                    translation_key="homekit_paired",
                ),
            ),
            "mlo_state": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="mlo_state",
                    name="Muti-Link Operation (MLO)",
                    translation_key="multi_link_operation",
                    target_type=EntityType.MESH,
                ),
            ),
            "node_steering_enabled": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="node_steering_enabled",
                    name="Node Steering",
                    target_type=EntityType.MESH,
                    translation_key="node_steering",
                ),
            ),
            "parental_control_schedule": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda device: (
                        device.parental_control_schedule.get("blocked_internet_access")
                        if device is not None
                        else None
                    ),
                    key="",
                    name="Blocked Times",
                    target_type=EntityType.DEVICE,
                    translation_key="blocked_times",
                    value_fn=lambda device: (
                        (
                            device.parental_control_schedule is not None
                            and device.parental_control_schedule.get(
                                "blocked_internet_access"
                            )
                            is not None
                            and any(
                                device.parental_control_schedule.get(
                                    "blocked_internet_access"
                                ).values()
                            )
                        )
                        if device is not None
                        else None
                    ),
                ),
            ),
            "sip_enabled": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="sip_enabled",
                    name="SIP",
                    target_type=EntityType.MESH,
                    translation_key="sip",
                ),
            ),
            "status": (
                LinksysVelopBinarySensorEntityDescription(
                    device_class=BinarySensorDeviceClass.CONNECTIVITY,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="status",
                    name="Status",
                    target_type=EntityType.DEVICE,
                    translation_key="status",
                ),
                LinksysVelopBinarySensorEntityDescription(
                    device_class=BinarySensorDeviceClass.CONNECTIVITY,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=status_extra_attributes,
                    key="status",
                    name="Status",
                    target_type=EntityType.NODE,
                    translation_key="status",
                ),
            ),
            "upnp_allow_change_settings": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="upnp_allow_change_settings",
                    name="UPnP Allow Users to Configure",
                    target_type=EntityType.MESH,
                    translation_key="upnp_allow_change_settings",
                ),
            ),
            "upnp_allow_disable_internet": (
                LinksysVelopBinarySensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="upnp_allow_disable_internet",
                    name="UPnP Allow Users to Disable Internet",
                    target_type=EntityType.MESH,
                    translation_key="upnp_allow_disable_internet",
                ),
            ),
            "wan_status": (
                LinksysVelopBinarySensorEntityDescription(
                    device_class=BinarySensorDeviceClass.CONNECTIVITY,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda mesh: (
                        {
                            "ip": cast(MeshSnapshot, mesh).wan_ip.value,
                            "dns": cast(MeshSnapshot, mesh).wan_dns.value or None,
                            "mac": cast(MeshSnapshot, mesh).wan_mac.value,
                        }
                        if mesh is not None
                        else None
                    ),
                    key="wan_status",
                    name="WAN Status",
                    target_type=EntityType.MESH,
                    translation_key="wan_status",
                ),
            ),
        }
    )
)


class LinksysVelopBinarySensorEntity(BinarySensorEntity):
    """Base class representing a binary sensor entity."""

    entity_description: LinksysVelopBinarySensorEntityDescription
    _entity_domain: str = ENTITY_DOMAIN


class LinksysVelopBinarySensorMultiUseEntity(
    LinksysVelopBinarySensorEntity, LinksysVelopMultiUseEntity
):
    """Linksys Velop binary sensor that uses the multi use DataUpdateCoordinator."""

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

        if self.entity_description.value_fn is not None:
            ret = self.entity_description.value_fn(self._get_target())
        elif self.entity_description.key:
            ret = getattr(
                self._get_target(),
                self.entity_description.key,
                None,
            )
            if isinstance(ret, MeshAttribute):
                ret = ret.value

        return ret


type LinksysVelopBinarySensorCoordinatorEntity = LinksysVelopBinarySensorMultiUseEntity


def _plan_static_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> EntityPlan[LinksysVelopBinarySensorEntityDescription]:
    """Plan mesh and device binary sensors.

    :param coordinator: The data update coordinator.
    :returns: The binary sensors to create and remove.
    """
    config = coordinator.config_entry
    mesh = coordinator.data.mesh
    devices = (
        {
            device.unique_id.value: device
            for device in mesh.devices
            if device.unique_id.value is not None
        }
        if mesh is not None
        else {}
    )
    placeholder_id = config.data.get(CONF_UI_PLACEHOLDER_DEVICE_ID)
    plans: list[EntityPlan[LinksysVelopBinarySensorEntityDescription]] = []
    for device_id in config.options.get(CONF_UI_DEVICES, []):
        target = devices.get(device_id)
        plan = build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=device_id,
            scope=EntityType.DEVICE,
            descriptions=ENTITIES,
            is_supported=lambda attr: hasattr(DeviceEntity, attr),
            can_create=lambda description, device_id=device_id, target=target: (
                device_id == placeholder_id
                or target is None
                or should_create_entity(description, target)
            ),
        )
        if mesh is not None:
            plan.remove.update(
                generate_unique_id(device_id, attr)
                for attr, descriptions in ENTITIES.items()
                if len(descriptions) == 1
                and not hasattr(DeviceEntity, attr)
                and descriptions[0].target_type is EntityType.DEVICE
            )
        plans.append(plan)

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
        channel = LinksysVelopBinarySensorEntityDescription(
            device_class=BinarySensorDeviceClass.RUNNING,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            key="",
            name="Channel Scanning",
            target_type=EntityType.MESH,
            translation_key="channel_scanning",
            value_fn=lambda _: (
                BlockingTasks.CHANNEL_SCAN in config.runtime_data.blocking_tasks
            ),
        )
        speedtest = LinksysVelopBinarySensorEntityDescription(
            device_class=BinarySensorDeviceClass.RUNNING,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            key="",
            name="Speedtest Status",
            target_type=EntityType.MESH,
            translation_key="speedtest_status",
            value_fn=lambda _: bool(config.runtime_data.speedtest_data),
        )
        plans.extend(
            (
                build_entity_plan(
                    platform=ENTITY_DOMAIN,
                    target_id=config.entry_id,
                    scope=EntityType.MESH,
                    descriptions={CAP_CHANNEL_SCAN: (channel,)},
                    is_supported=lambda capability: has_capability(
                        mesh.capabilities, capability
                    ),
                    can_create=lambda description: True,
                ),
                build_entity_plan(
                    platform=ENTITY_DOMAIN,
                    target_id=config.entry_id,
                    scope=EntityType.MESH,
                    descriptions={"speedtest_results": (speedtest,)},
                    is_supported=lambda attr: hasattr(mesh, attr),
                    can_create=lambda description: True,
                ),
            )
        )
    plan = combine_entity_plans(*plans, platform=ENTITY_DOMAIN)
    if mesh is None:
        plan.remove.clear()
    else:
        # These binary sensors were replaced by other platforms.
        plan.remove.update(
            generate_unique_id(config.entry_id, name)
            for name in ("upnp", "mac_filtering")
        )
    return plan


def _plan_node_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    node_ids: set[str],
) -> EntityPlan[LinksysVelopBinarySensorEntityDescription]:
    """Plan binary sensors for the selected nodes.

    :param coordinator: The data update coordinator.
    :param node_ids: The node IDs to plan.
    :returns: The binary sensors to create and remove.
    """
    mesh = coordinator.data.mesh
    if mesh is None:
        return EntityPlan(platform=ENTITY_DOMAIN)
    nodes = {
        node.unique_id.value: node
        for node in mesh.nodes
        if node.unique_id.value is not None
    }
    return combine_entity_plans(
        *(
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
        ),
        platform=ENTITY_DOMAIN,
    )


def _create_planned_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    plan: EntityPlan[LinksysVelopBinarySensorEntityDescription],
) -> tuple[LinksysVelopBinarySensorCoordinatorEntity, ...]:
    """Create binary sensors from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The binary sensors to create.
    :returns: The planned binary sensors.
    """
    return tuple(
        LinksysVelopBinarySensorMultiUseEntity(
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
    """Initialise a binary sensor."""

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
