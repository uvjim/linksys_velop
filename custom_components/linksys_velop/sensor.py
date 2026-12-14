"""Sensor entities for Linksys Velop."""

# region #-- imports --#
import copy
import datetime as dt
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Any, cast, override

from homeassistant.components.sensor import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT, UnitOfDataRate
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from pyvelop.mesh import (
    MacFilteringMode,
    MeshSnapshot,
    SpeedtestExitCode,
    SpeedtestResult,
    SpeedtestStatus,
)
from pyvelop.mesh_attribute import MeshAttribute
from pyvelop.mesh_entity import (
    AdapterInfo,
    ConnectionType,
    DeviceEntity,
    EthernetPortConnection,
    EthernetPortType,
    NodeAdapterInfo,
    NodeEntity,
    NodeType,
    SignalStrength,
)

from .const import CONF_NODE_IMAGES, CONF_UI_DEVICES, CONF_UI_PLACEHOLDER_DEVICE_ID
from .coordinator import (
    LinksysVelopConfigEntry,
    LinksysVelopDataUpdateCoordinatorMultiUse,
)
from .entities import (
    EntityType,
    LinksysVelopEntityContext,
    LinksysVelopEntityDescription,
    LinksysVelopMultiUseEntity,
    TargetEntityType,
    has_wireless_device_adapter,
    is_secondary_node_with_backhaul,
    is_secondary_node_with_potentially_wireless_backhaul,
    should_create_entity,
)
from .entity_setup import setup_entity_platform
from .helpers import generate_unique_id, remove_velop_entity_from_registry
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))


@dataclass(frozen=True, kw_only=True)
class LinksysVelopSensorEntityDescription(
    LinksysVelopEntityDescription, SensorEntityDescription
):
    """Describes Velop sensor entity."""

    name: str = field()
    esa_fn: Callable[[TargetEntityType], dict[str, Any]] | None = None
    pic_fn: (
        Callable[
            [LinksysVelopDataUpdateCoordinatorMultiUse, TargetEntityType], str | None
        ]
        | None
    ) = None
    value_fn: (
        Callable[
            [
                LinksysVelopDataUpdateCoordinatorMultiUse,
                TargetEntityType,
            ],
            StateType | dt.date | dt.datetime | Decimal,
        ]
        | None
    ) = None


def get_generic_adapter_info_for_node_or_device(
    adapter_info: AdapterInfo | NodeAdapterInfo,
) -> Mapping[str, Any]:
    """Build the common adapter attributes used when populating extra state attribues.

    :param adapter_info: `AdapterInfo` for a device or `NodeAdapterInfo` for a node.
    :return: A mapping containing the common adapter attributes.
    """

    connection_type: str | None = get_adapter_info_by_key(adapter_info, "type")
    ret: dict[str, Any] = {
        "guest_network": get_adapter_info_by_key(adapter_info, "guest_network"),
        "ip": get_adapter_info_by_key(adapter_info, "ip"),
        "ipv6": get_adapter_info_by_key(adapter_info, "ipv6"),
        "mac": get_adapter_info_by_key(adapter_info, "mac"),
        "negotiated_mbps": get_adapter_info_by_key(adapter_info, "negotiated_mbps"),
        "type": connection_type.lower() if connection_type else None,
    }
    if adapter_info.type == ConnectionType.WIRELESS:
        signal_strength: str | None = get_adapter_info_by_key(
            adapter_info, "signal_strength"
        )
        ret.update(
            {
                "band": get_adapter_info_by_key(adapter_info, "band"),
                "rssi_dbm": get_adapter_info_by_key(adapter_info, "rssi_dbm"),
                "rssi_dbm_timestamp": get_adapter_info_by_key(
                    adapter_info, "rssi_dbm_timestamp"
                ),
                "signal_strength": signal_strength.lower() if signal_strength else None,
            }
        )

    return ret


def get_adapter_info_by_key(
    adapter_info: AdapterInfo | NodeAdapterInfo,
    key: str,
) -> Any:
    """Retrieve the given attribute from the given `AdapterInfo` or `NodeAdapterInfo` object.

    :param adapter_info: `AdapterInfo` for a device or `NodeAdapterInfo` for a node.
    :param key: Name of the attribute that should be retrieved.
    :return: Attribute value if available or `None`. The value is unwrapped if it is of type `MeshAttribute`.
    """

    attr = getattr(adapter_info, key, None)
    return attr.value if isinstance(attr, MeshAttribute) else attr


def get_devices(mesh: TargetEntityType, state: bool = True) -> list[dict[str, Any]]:
    """Get the matching devices from the Mesh.

    :param mesh: `MeshSnapshot` containing the data to be queried.
    :param state: Desired state for the device, `True` is connected.
    :return: list of details for the matching devices.
    """
    ret: list[dict[str, Any]] = []

    if not isinstance(mesh, MeshSnapshot):
        return ret

    for device in mesh.devices:
        if device.status.value == state:
            props: dict[str, Any] = {
                "name": device.name.value,
                "id": device.unique_id.value,
            }
            adi: AdapterInfo | None = next(
                (adapter for adapter in device.adapter_info), None
            )
            if adi is not None and device.status.value:
                props.update(get_generic_adapter_info_for_node_or_device(adi))
                props["parent_name"] = device.parent_name.value
            ret.append(props)

    return ret


def get_device_adapter_info(device: DeviceEntity, key: str) -> Any:
    """Retrieve the give details about a device adapter.

    :param device: `DeviceEntity` representing the device to retrieve data for.
    :return: Attribute value if available or `None`. The value is unwrapped if it is of type `MeshAttribute`.
    """

    ret: Any = None
    adi: AdapterInfo | None = next(iter(device.adapter_info), None)
    if adi is not None:
        ret = get_adapter_info_by_key(adi, key)

    return ret


def _get_ethernet_port_connection(
    target: TargetEntityType, port_index: int, port_type: EthernetPortType
) -> EthernetPortConnection | None:
    """Get the details about the ethernet port with the specified details.

    :param target: `NodeEntity` that should be queried for the port details.
    :param port_index: Index number of the port.
    :param port_type: Port type.
    :returns: `EthernetPortConnection` object if the port was found, `None` otherwise.
    """

    if isinstance(target, NodeEntity) and target.ethernet_port_info.value:
        return next(
            (
                e
                for e in target.ethernet_port_info.value
                if e.kind == port_type and e.index == port_index
            ),
            None,
        )

    return None


def get_node_backhaul_info(node: NodeEntity, key: str) -> Any:
    """Get the given backhaul property."""

    ret: Any = None
    if node.backhaul is not None:
        ret = getattr(node.backhaul, key, None)

    return ret


def get_node_devices(node: NodeEntity) -> list[dict[str, Any]]:
    """Get the details needed for the connected devices extra attributes.

    :param node: `NodeEntity` to query for devices.
    :return: list of details for the matching devices.
    """

    ret: list[dict[str, Any]] = []
    for device in node.connected_devices:
        props: dict[str, Any] = {
            "name": device.name.value,
            "id": device.unique_id.value,
        }
        adi: AdapterInfo | None = next((adi for adi in device.adapter_info), None)
        if adi is not None:
            props.update(get_generic_adapter_info_for_node_or_device(adi))
        ret.append(props)

    return ret


def get_node_picture(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse, target: TargetEntityType
) -> str | None:
    """Retrieve the path to the icon to show for target.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param target: The mesh entity to retrieve the icon for.
    :returns: Path to the icon.
    """

    if not isinstance(target, NodeEntity):
        return

    prefix: str = coordinator.config_entry.options.get(CONF_NODE_IMAGES, "")
    if not prefix:
        return

    return f"{prefix.rstrip('/').strip()}/{target.model}.png"


def get_speedtest_data(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse, name: str
) -> StateType | dt.date | dt.datetime | Decimal:
    """Retrieve the specified property for Speedtest properties.

    Priortiy is given to data when a Speedtest is in progress.

    :param coordinator:
    :param name:
    :return: the required data
    """

    speedtest_results: SpeedtestResult | None = (
        coordinator.config_entry.runtime_data.speedtest_data
    )
    if speedtest_results is None and coordinator.data.mesh is not None:
        speedtest_results = coordinator.data.mesh.speedtest_latest_complete.value

    if speedtest_results is None or not hasattr(speedtest_results, name):
        return None

    return getattr(speedtest_results, name, None)


def get_speedtest_enum(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse, name: str
) -> str | None:
    """Retrieve the specified Speedtest property as a lower-cased enum option.

    :param coordinator:
    :param name:
    :return: the lower-cased value or None if there is no value
    """

    ret: StateType | dt.date | dt.datetime | Decimal = get_speedtest_data(
        coordinator, name
    )

    return str(ret).lower() if ret is not None else None


ENTITIES: Mapping[str, tuple[LinksysVelopSensorEntityDescription, ...]] = (
    MappingProxyType(
        {
            "adapter_info": (
                LinksysVelopSensorEntityDescription(
                    create_predicate=has_wireless_device_adapter,
                    device_class=SensorDeviceClass.ENUM,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Friendly Signal Strength",
                    options=[val.lower() for val in SignalStrength],
                    requires_device_online=True,
                    requires_wireless_device=True,
                    target_type=EntityType.DEVICE,
                    translation_key="friendly_signal_strength",
                    value_fn=lambda coordinator, target: (
                        str(get_device_adapter_info(target, "signal_strength")).lower()
                        if isinstance(target, DeviceEntity)
                        and get_device_adapter_info(target, "signal_strength")
                        is not None
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="IP",
                    requires_device_online=True,
                    target_type=EntityType.DEVICE,
                    translation_key="ip",
                    value_fn=lambda coordinator, target: (
                        get_device_adapter_info(target, "ip")
                        if isinstance(target, DeviceEntity)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="IPv6",
                    requires_device_online=True,
                    target_type=EntityType.DEVICE,
                    translation_key="ipv6",
                    value_fn=lambda coordinator, target: (
                        get_device_adapter_info(target, "ipv6")
                        if isinstance(target, DeviceEntity)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="MAC",
                    target_type=EntityType.DEVICE,
                    translation_key="mac",
                    value_fn=lambda coordinator, target: (
                        get_device_adapter_info(target, "mac")
                        if isinstance(target, DeviceEntity)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    create_predicate=has_wireless_device_adapter,
                    device_class=SensorDeviceClass.SIGNAL_STRENGTH,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Signal Strength",
                    native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
                    requires_device_online=True,
                    requires_wireless_device=True,
                    target_type=EntityType.DEVICE,
                    translation_key="signal_strength",
                    value_fn=lambda coordinator, target: (
                        get_device_adapter_info(target, "rssi_dbm")
                        if isinstance(target, DeviceEntity)
                        else None
                    ),
                ),
            ),
            "backhaul": (
                LinksysVelopSensorEntityDescription(
                    create_predicate=is_secondary_node_with_backhaul,
                    device_class=SensorDeviceClass.TIMESTAMP,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Backhaul Last Checked",
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="backhaul_last_checked",
                    value_fn=lambda coordinator, target: (
                        get_node_backhaul_info(target, "last_checked")
                        if isinstance(target, NodeEntity)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    create_predicate=is_secondary_node_with_backhaul,
                    device_class=SensorDeviceClass.DATA_RATE,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Backhaul Speed",
                    native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
                    requires_device_online=True,
                    suggested_display_precision=2,
                    target_type=EntityType.NODE,
                    translation_key="backhaul_speed",
                    value_fn=lambda coordinator, target: (
                        get_node_backhaul_info(target, "speed_mbps")
                        if isinstance(target, NodeEntity)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    create_predicate=is_secondary_node_with_backhaul,
                    device_class=SensorDeviceClass.ENUM,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Backhaul Type",
                    options=[v.lower() for v in ConnectionType],
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="backhaul_connection_type",
                    value_fn=lambda coordinator, target: (
                        cast(
                            ConnectionType,
                            get_node_backhaul_info(target, "connection"),
                        ).lower()
                        if isinstance(target, NodeEntity)
                        and get_node_backhaul_info(target, "connection")
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    create_predicate=is_secondary_node_with_backhaul,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda target: {
                        "parent_ip": (
                            target.parent_ip if isinstance(target, NodeEntity) else None
                        )
                    },
                    key="parent_name",
                    name="Parent",
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="parent_name",
                ),
                LinksysVelopSensorEntityDescription(
                    create_predicate=is_secondary_node_with_potentially_wireless_backhaul,
                    device_class=SensorDeviceClass.ENUM,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Backhaul Friendly Signal Strength",
                    options=[v.lower() for v in SignalStrength],
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="backhaul_friendly_signal_strength",
                    value_fn=lambda coordinator, target: (
                        cast(
                            SignalStrength,
                            get_node_backhaul_info(target, "signal_strength"),
                        ).lower()
                        if isinstance(target, NodeEntity)
                        and get_node_backhaul_info(target, "signal_strength")
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    create_predicate=is_secondary_node_with_potentially_wireless_backhaul,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    device_class=SensorDeviceClass.SIGNAL_STRENGTH,
                    key="",
                    name="Backhaul Signal Strength",
                    native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="backhaul_signal_strength",
                    value_fn=lambda coordinator, target: (
                        get_node_backhaul_info(target, "rssi_dbm")
                        if isinstance(target, NodeEntity)
                        else None
                    ),
                ),
            ),
            "connected_devices": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda target: (
                        {"devices": get_node_devices(target)}
                        if isinstance(target, NodeEntity)
                        and len(target.connected_devices)
                        else {}
                    ),
                    key="",
                    name="Connected Devices",
                    requires_device_online=True,
                    state_class=SensorStateClass.MEASUREMENT,
                    target_type=EntityType.NODE,
                    translation_key="connected_devices",
                    value_fn=lambda coordinator, target: (
                        len(target.connected_devices)
                        if isinstance(target, NodeEntity)
                        else None
                    ),
                ),
            ),
            "description": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="description",
                    name="Description",
                    target_type=EntityType.DEVICE,
                    translation_key="description",
                ),
            ),
            "devices": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda target: (
                        {"devices": get_devices(target, False)}
                        if get_devices(target, False)
                        else {}
                    ),
                    key="",
                    name="Offline Devices",
                    state_class=SensorStateClass.MEASUREMENT,
                    target_type=EntityType.MESH,
                    translation_key="offline_devices",
                    value_fn=lambda coordinator, target: (
                        len(get_devices(target, False))
                        if isinstance(target, MeshSnapshot)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda target: (
                        {"devices": get_devices(target)} if get_devices(target) else {}
                    ),
                    key="",
                    name="Online Devices",
                    state_class=SensorStateClass.MEASUREMENT,
                    target_type=EntityType.MESH,
                    translation_key="online_devices",
                    value_fn=lambda coordinator, target: (
                        len(get_devices(target))
                        if isinstance(target, MeshSnapshot)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda target: (
                        {
                            "devices": (
                                [
                                    device
                                    for device in get_devices(target)
                                    if device.get("guest_network")
                                ]
                            )
                        }
                        if [
                            device
                            for device in get_devices(target)
                            if device.get("guest_network")
                        ]
                        else {}
                    ),
                    key="",
                    name="Guest Devices",
                    state_class=SensorStateClass.MEASUREMENT,
                    target_type=EntityType.MESH,
                    translation_key="guest_devices",
                    value_fn=lambda coordinator, target: (
                        len(
                            [
                                device
                                for device in get_devices(target)
                                if device.get("guest_network")
                            ]
                        )
                        if isinstance(target, MeshSnapshot)
                        else None
                    ),
                ),
            ),
            "dhcp_reservations": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    esa_fn=lambda target: (
                        {
                            "reservations": target.dhcp_reservations.to_dict(),
                        }
                        if isinstance(target, MeshSnapshot) and target.dhcp_reservations
                        else {}
                    ),
                    key="",
                    name="DHCP Reservations",
                    state_class=SensorStateClass.MEASUREMENT,
                    target_type=EntityType.MESH,
                    translation_key="dhcp_reservations",
                    value_fn=lambda coordinator, target: (
                        len(target.dhcp_reservations)
                        if isinstance(target, MeshSnapshot)
                        else None
                    ),
                ),
            ),
            "last_update_check": (
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.TIMESTAMP,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Last Update Check",
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="last_update_check",
                    value_fn=lambda coordinator, target: (
                        target.last_update_check.value
                        if isinstance(target, NodeEntity)
                        and target.last_update_check.value is not None
                        else None
                    ),
                ),
            ),
            "mac_filtering_addresses": (
                LinksysVelopSensorEntityDescription(
                    entity_registry_enabled_default=False,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda target: (
                        {"addresses": target.mac_filtering_addresses.value}
                        if isinstance(target, MeshSnapshot)
                        and target.mac_filtering_addresses.value
                        else {}
                    ),
                    key="mac_filtering_addresses",
                    name="Filtered MAC Addresses",
                    target_type=EntityType.MESH,
                    translation_key="mac_filtering_addresses",
                    value_fn=lambda coordinator, target: (
                        len(target.mac_filtering_addresses.value)
                        if isinstance(target, MeshSnapshot)
                        and target.mac_filtering_addresses.value
                        else None
                    ),
                ),
            ),
            "mac_filtering_mode": (
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.ENUM,
                    entity_registry_enabled_default=False,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="mac_filtering_mode",
                    name="MAC Filtering Mode",
                    options=[mac_mode.value.lower() for mac_mode in MacFilteringMode],
                    target_type=EntityType.MESH,
                    translation_key="mac_filtering_mode",
                    value_fn=lambda coordinator, target: (
                        target.mac_filtering_mode.value.lower()
                        if isinstance(target, MeshSnapshot)
                        and target.mac_filtering_mode.value
                        else None
                    ),
                ),
            ),
            "manufacturer": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="manufacturer",
                    name="Manufacturer",
                    target_type=EntityType.DEVICE,
                    translation_key="manufacturer",
                ),
            ),
            "model": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="model",
                    name="Model",
                    target_type=EntityType.DEVICE,
                    translation_key="model",
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="model",
                    name="Model",
                    pic_fn=get_node_picture,
                    target_type=EntityType.NODE,
                    translation_key="model",
                ),
            ),
            "operating_system": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="operating_system",
                    name="Operating System",
                    target_type=EntityType.DEVICE,
                    translation_key="operating_system",
                ),
            ),
            "parent_name": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="parent_name",
                    name="Parent",
                    requires_device_online=True,
                    translation_key="parent_name",
                    target_type=EntityType.DEVICE,
                ),
            ),
            "parental_control_schedule": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    esa_fn=lambda target: (
                        {
                            "sites": target.parental_control_schedule.value.get(
                                "blocked_sites", []
                            )
                        }
                        if isinstance(target, DeviceEntity)
                        and target.parental_control_schedule.value.get(
                            "blocked_sites", []
                        )
                        else {}
                    ),
                    key="",
                    name="Blocked Sites",
                    state_class=SensorStateClass.MEASUREMENT,
                    target_type=EntityType.DEVICE,
                    translation_key="blocked_sites",
                    value_fn=lambda coordinator, target: (
                        len(
                            target.parental_control_schedule.value.get(
                                "blocked_sites", []
                            )
                        )
                        if isinstance(target, DeviceEntity)
                        else None
                    ),
                ),
            ),
            "serial": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="serial",
                    name="Serial",
                    target_type=EntityType.DEVICE,
                    translation_key="serial",
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="serial",
                    name="Serial",
                    target_type=EntityType.NODE,
                    translation_key="serial",
                ),
            ),
            "speedtest_latest_complete": (
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.DATA_RATE,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Speedtest Download Bandwidth",
                    native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
                    suggested_display_precision=2,
                    target_type=EntityType.MESH,
                    translation_key="download_bandwidth",
                    value_fn=lambda coordinator, target: (
                        get_speedtest_data(coordinator, "download_bandwidth")
                        if isinstance(
                            coordinator, LinksysVelopDataUpdateCoordinatorMultiUse
                        )
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.TIMESTAMP,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Speedtest Last Run",
                    target_type=EntityType.MESH,
                    translation_key="speedtest_last_run",
                    value_fn=lambda coordinator, target: (
                        get_speedtest_data(coordinator, "timestamp")
                        if isinstance(
                            coordinator, LinksysVelopDataUpdateCoordinatorMultiUse
                        )
                        and get_speedtest_data(coordinator, "timestamp")
                        != dt.datetime.min.replace(tzinfo=dt.UTC)
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Speedtest Latency",
                    native_unit_of_measurement="ms",
                    target_type=EntityType.MESH,
                    translation_key="speedtest_latency",
                    value_fn=lambda coordinator, target: (
                        get_speedtest_data(coordinator, "latency")
                        if isinstance(
                            coordinator, LinksysVelopDataUpdateCoordinatorMultiUse
                        )
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.ENUM,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Speedtest Progress",
                    options=[val.lower() for val in SpeedtestStatus],
                    target_type=EntityType.MESH,
                    translation_key="speedtest_progress",
                    value_fn=lambda coordinator, target: (
                        get_speedtest_enum(coordinator, "friendly_status")
                        if isinstance(
                            coordinator, LinksysVelopDataUpdateCoordinatorMultiUse
                        )
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.ENUM,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Speedtest Result",
                    options=[val.lower() for val in SpeedtestExitCode],
                    target_type=EntityType.MESH,
                    translation_key="speedtest_result",
                    value_fn=lambda coordinator, target: (
                        get_speedtest_enum(coordinator, "exit_code")
                        if isinstance(
                            coordinator, LinksysVelopDataUpdateCoordinatorMultiUse
                        )
                        else None
                    ),
                ),
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.DATA_RATE,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    key="",
                    name="Speedtest Upload Bandwidth",
                    native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
                    suggested_display_precision=2,
                    target_type=EntityType.MESH,
                    translation_key="upload_bandwidth",
                    value_fn=lambda coordinator, target: (
                        get_speedtest_data(coordinator, "upload_bandwidth")
                        if isinstance(
                            coordinator, LinksysVelopDataUpdateCoordinatorMultiUse
                        )
                        else None
                    ),
                ),
            ),
            "storage_available": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    esa_fn=lambda target: (
                        {"partitions": (target.storage_available.value)}
                        if isinstance(target, MeshSnapshot)
                        and target.storage_available.value
                        else {}
                    ),
                    key="",
                    name="Available Storage",
                    state_class=SensorStateClass.MEASUREMENT,
                    target_type=EntityType.MESH,
                    translation_key="available_storage",
                    value_fn=lambda coordinator, target: (
                        len(target.storage_available.value)
                        if isinstance(target, MeshSnapshot)
                        else None
                    ),
                ),
            ),
            "type": (
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.ENUM,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="",
                    name="Type",
                    options=[member.value for member in NodeType],
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="node_type",
                    value_fn=lambda coordinator, target: (
                        target.type.value if isinstance(target, NodeEntity) else None
                    ),
                ),
            ),
            "unique_id": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="unique_id",
                    name="ID",
                    target_type=EntityType.DEVICE,
                    translation_key="id",
                ),
            ),
            "last_reboot": (
                LinksysVelopSensorEntityDescription(
                    device_class=SensorDeviceClass.UPTIME,
                    entity_registry_enabled_default=False,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="last_reboot",
                    name="Last Reboot",
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    translation_key="node_last_reboot",
                ),
            ),
            "wan_ip": (
                LinksysVelopSensorEntityDescription(
                    entity_category=EntityCategory.DIAGNOSTIC,
                    key="wan_ip",
                    name="WAN IP",
                    target_type=EntityType.MESH,
                    translation_key="wan_ip",
                ),
            ),
        }
    )
)


class LinksysVelopSensorEntity(SensorEntity):
    """Base class representing a sensor entity."""

    entity_description: LinksysVelopSensorEntityDescription
    _entity_domain: str = ENTITY_DOMAIN
    _unrecorded_attributes = frozenset({"devices"})


class LinksysVelopSensorMultiUseEntity(
    LinksysVelopSensorEntity, LinksysVelopMultiUseEntity
):
    """Linksys Velop sensor that uses multi use DataUpdateCoordinator."""

    @property
    @override
    def entity_picture(self) -> str | None:

        ret: str | None = None
        if self.entity_description.pic_fn is not None:
            ret = self.entity_description.pic_fn(self.coordinator, self._get_target())

        return ret

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:

        ret: dict[str, Any] | None = None

        if self.entity_description.esa_fn is not None:
            ret = self.entity_description.esa_fn(self._get_target())

        return ret

    @property
    @override
    def native_value(self) -> StateType | dt.date | dt.datetime | Decimal:

        ret: StateType | dt.date | dt.datetime | Decimal = None
        target: TargetEntityType = self._get_target()
        if self.entity_description.value_fn is not None:
            ret = self.entity_description.value_fn(self.coordinator, target)
        elif self.entity_description.key:
            ret = getattr(target, self.entity_description.key, None)
            if isinstance(ret, MeshAttribute):
                ret = ret.value

        return ret


type LinksysVelopSensorCoordinatorEntity = LinksysVelopSensorMultiUseEntity


def _init_device_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> tuple[LinksysVelopSensorCoordinatorEntity, ...]:
    """Create entities that target specific devices.

    :param coordinator: The data update coordinator.
    :return: A tuple of initialised device entities.
    """
    config_entry = coordinator.config_entry
    device_ids = config_entry.options.get(CONF_UI_DEVICES, [])
    placeholder_id = config_entry.data.get(CONF_UI_PLACEHOLDER_DEVICE_ID)
    mesh_data = coordinator.data.mesh

    devices_by_id = (
        {
            device.unique_id.value: device
            for device in mesh_data.devices
            if device.unique_id.value is not None
        }
        if mesh_data is not None
        else {}
    )

    descriptions = [
        entity
        for attr, entities in ENTITIES.items()
        if hasattr(DeviceEntity, attr)
        for entity in entities
        if entity.target_type is EntityType.DEVICE
    ]

    entities: list[LinksysVelopSensorCoordinatorEntity] = []

    for device_id in device_ids:
        target = devices_by_id.get(device_id)
        device_descriptions = descriptions

        if device_id != placeholder_id and target is not None:
            device_descriptions = [
                description
                for description in descriptions
                if should_create_entity(description, target)
            ]

        entities.extend(
            LinksysVelopSensorMultiUseEntity(
                entity_context=LinksysVelopEntityContext(unique_id=device_id),
                coordinator=coordinator,
                description=description,
            )
            for description in device_descriptions
        )

    return tuple(entities)


def _init_mesh_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> tuple[LinksysVelopSensorCoordinatorEntity, ...]:
    """Create entities that target the mesh network.

    :param coordinator: The data update coordinator.
    :return: A tuple of initialised device entities.
    """
    config_entry = coordinator.config_entry
    mesh_data = coordinator.data.mesh
    context = LinksysVelopEntityContext(unique_id=config_entry.entry_id)

    descriptions = [
        entity
        for attr, entities in ENTITIES.items()
        if hasattr(mesh_data, attr)
        for entity in entities
        if entity.target_type is EntityType.MESH
    ]

    return tuple(
        LinksysVelopSensorMultiUseEntity(
            entity_context=context,
            coordinator=coordinator,
            description=description,
        )
        for description in descriptions
    )


def _init_node_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    known_nodes: set[str],
) -> tuple[LinksysVelopSensorCoordinatorEntity, ...]:
    """Create entities that target individual nodes.

    :param coordinator: The coordinator providing the runtime data.
    :param known_nodes: A set of node IDs that have already been initialised.
    :return: A tuple of node-targeted update entities.
    """
    mesh_data = coordinator.data.mesh
    if mesh_data is None:
        return ()

    nodes_by_id = {
        node.unique_id.value: node
        for node in mesh_data.nodes
        if node.unique_id.value is not None
    }

    new_node_ids = set(nodes_by_id.keys()) - known_nodes
    known_nodes.update(new_node_ids)

    # retrieve all node targeted descriptions
    candidate_descriptions = [
        entity
        for attr, entities in ENTITIES.items()
        if hasattr(NodeEntity, attr)
        for entity in entities
        if entity.target_type == EntityType.NODE
    ]

    entities: list[LinksysVelopSensorCoordinatorEntity] = []

    def _make_ethernet_port_info_esa_fn(port_index: int, port_type: EthernetPortType):
        """Create a value retrieval function for ethernet port extra state attributes.

        This factory function captures the port index and type to generate a
        callable that returns a dictionary of attributes for the extra state attributes.

        :param port_index: The numerical index of the ethernet port.
        :param port_type: The type of ethernet port to query.
        :return: A function that accepts a target to retrieve port attributes.
        """

        def esa_fn(target: TargetEntityType) -> dict[str, Any]:
            """Retrieve the extra state attributes for the captured ethernet port.

            Queries the connection information for the target device and returns
            the port data as a dictionary, excluding the negotiated speed because that is the main
            sensor value.

            :param target: The entity target from which to retrieve port information.
            :return: A dictionary containing the port data if connected; otherwise, an empty dictionary.
            """

            if epi := _get_ethernet_port_connection(target, port_index, port_type):
                ret = copy.deepcopy(epi.to_dict())
                ret.pop("negotiated_speed_mbps")
                return {"data": ret}

            return {}

        return esa_fn

    def _make_ethernet_port_info_value_fn(
        port_index: int, port_type: EthernetPortType, key: str
    ):
        """Create a value retrieval function for a specific ethernet port attribute.

        This factory function captures the port index and attribute key to generate
        a compatible callable that can be used by the sensor entity description.

        :param port_index: The numerical index of the ethernet port.
        :param port_type: The type of ethernet port to query.
        :param key: The attribute name to retrieve from the port connection data.
        :return: A function that accepts a coordinator and target to retrieve the port value.
        """

        def value_fn(
            coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
            target: TargetEntityType,
        ) -> StateType | dt.date | dt.datetime | Decimal:
            """Retrieve the specified attribute for the captured ethernet port.

            Queries the connection information for the target device and returns
            the value associated with the predefined key if the connection exists.

            :param coordinator: The data update coordinator for the Velop system.
            :param target: The entity target from which to retrieve port information.
            :return: The attribute value if found and the port is connected; otherwise, None.
            """

            if epi := _get_ethernet_port_connection(target, port_index, port_type):
                return getattr(epi, key, None)

            return None

        return value_fn

    # establish entity descriptions per node
    for node_id in new_node_ids:
        node = nodes_by_id[node_id]
        node_descriptions = list(candidate_descriptions)

        if hasattr(node, "ethernet_port_info"):
            node_descriptions.extend(
                [
                    LinksysVelopSensorEntityDescription(
                        device_class=SensorDeviceClass.DATA_RATE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        entity_registry_enabled_default=False,
                        esa_fn=_make_ethernet_port_info_esa_fn(port.index, port.kind),
                        icon=(
                            "mdi:ethernet-off"
                            if port.speed.lower() == "none"
                            else "mdi:ethernet"
                        ),
                        key="",
                        name=f"{port.kind} Port {port.index}",
                        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
                        requires_device_online=True,
                        target_type=EntityType.NODE,
                        translation_key="ethernet_port_info",
                        translation_placeholders={
                            "port_index": str(port.index),
                            "port_type": port.kind.upper(),
                        },
                        value_fn=_make_ethernet_port_info_value_fn(
                            port.index, port.kind, "negotiated_speed_mbps"
                        ),
                    )
                    for port in node.ethernet_port_info.value
                ]
            )

        # establish the entity descriptions pertinent to the node
        node_descriptions = [
            description
            for description in node_descriptions
            if should_create_entity(description, node)
        ]

        context = LinksysVelopEntityContext(unique_id=node_id)
        entities.extend(
            LinksysVelopSensorMultiUseEntity(
                entity_context=context,
                coordinator=coordinator,
                description=desc,
            )
            for desc in node_descriptions
        )

    return tuple(entities)


def _remove_stale_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> None:
    """Remove entities that are no longer required by the mesh.

    :param coordinator: The coordinator providing the runtime data.
    """
    mesh_data = coordinator.data.mesh
    config_entry = coordinator.config_entry
    if mesh_data is None:
        return

    entities_to_remove: set[str] = set()

    # remove stale mesh entities.
    mesh_entities = {
        entity.name
        for attr, entities in ENTITIES.items()
        if not hasattr(mesh_data, attr)
        for entity in entities
        if entity.target_type == EntityType.MESH
    }
    entities_to_remove.update(
        generate_unique_id(config_entry.entry_id, entity) for entity in mesh_entities
    )

    # remove stale device entities.
    device_entities = {
        entity.name
        for attr, entities in ENTITIES.items()
        if not hasattr(DeviceEntity, attr)
        for entity in entities
        if entity.target_type == EntityType.DEVICE
    }
    entities_to_remove.update(
        generate_unique_id(device_id, entity)
        for device_id in config_entry.options.get(CONF_UI_DEVICES, [])
        for entity in device_entities
    )

    # remove stale node entities.
    node_entities = {
        entity.name
        for attr, entities in ENTITIES.items()
        if not hasattr(NodeEntity, attr)
        for entity in entities
        if entity.target_type == EntityType.NODE
    }
    entities_to_remove.update(
        generate_unique_id(str(node.unique_id.value), entity)
        for node in mesh_data.nodes
        for entity in node_entities
    )

    # remove node entities when backhaul is unavailable.
    for node in mesh_data.nodes:
        node_id = str(node.unique_id.value)
        if not hasattr(node, "backhaul"):
            remove_backhaul_entity_suffix: dict[str, tuple[str, ...]] = {
                "common": (
                    "backhaul_friendly_signal_strength",
                    "backhaul_signal_strength",
                ),
                "secondary": (
                    "backhaul_last_checked",
                    "backhaul_speed",
                    "backhaul_type",
                    "parent",
                ),
            }
            entities_to_remove.update(
                generate_unique_id(node_id, suffix)
                for suffix in remove_backhaul_entity_suffix.get("common", ())
            )
            if node.type == NodeType.SECONDARY:
                entities_to_remove.update(
                    generate_unique_id(node_id, suffix)
                    for suffix in remove_backhaul_entity_suffix.get("secondary", ())
                )

    for entity_unique_id in entities_to_remove:
        remove_velop_entity_from_registry(
            coordinator.hass, config_entry.entry_id, entity_unique_id, ENTITY_DOMAIN
        )


def create_node_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    known_nodes: set[str],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create new node entities if they have been discovered.

    :param coordinator: The data update coordinator.
    :param known_nodes: A set of node IDs that have already been initialised.
    :param async_add_entities: Callback to add entities to Home Assistant.
    """
    entities_to_add = _init_node_entities(coordinator, known_nodes)
    if entities_to_add:
        async_add_entities(entities_to_add)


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


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Initialise the Linksys Velop sensors.

    :param hass: The Home Assistant instance.
    :param config_entry: The configuration entry for the device.
    :param async_add_entities: Callback to add entities to Home Assistant.
    """

    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse = (
        config_entry.runtime_data.coordinator
    )
    known_nodes: set[str] = set()

    setup_entity_platform(
        config_entry,
        async_add_entities,
        remove_stale_entities=_remove_stale_entities,
        create_static_entities=create_static_entities,
        create_node_entities=lambda: create_node_entities(
            coordinator, known_nodes, async_add_entities
        ),
    )
