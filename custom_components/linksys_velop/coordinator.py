"""Update Coordinators."""

# region #-- imports --#
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from pyvelop.exceptions import (
    MeshAdminAccountLocked,
    MeshConnectionError,
    MeshDeviceDbFailure,
    MeshDeviceNotFoundResponse,
    MeshException,
    MeshInvalidCredentials,
    MeshNodeNotPrimary,
    MeshTimeoutError,
)
from pyvelop.mesh import Mesh, MeshSnapshot, SpeedtestResult
from pyvelop.mesh_entity import DeviceEntity, NodeEntity, NodeType

from .const import (
    CONF_API_REQUEST_TIMEOUT,
    CONF_DEVICE_TRACKERS,
    CONF_EVENTS_OPTIONS,
    CONF_EVENTS_WAIT_IP,
    CONF_SCAN_INTERVAL_DEVICE_TRACKER,
    CONF_UI_DEVICES,
    CONF_UI_PLACEHOLDER_DEVICE_ID,
    DEF_API_REQUEST_TIMEOUT,
    DEF_EVENTS_OPTIONS,
    DEF_EVENTS_WAIT_IP,
    DEF_SCAN_INTERVAL,
    DEF_SCAN_INTERVAL_DEVICE_TRACKER,
    DOMAIN,
    EventSubTypes,
)
from .exceptions import (
    BlockingTaskRunning,
    CoordinatorTimeout,
    GeneralException,
)
from .helpers import generate_unique_id, get_event_signal, get_registry_device
from .logger import Logger
from .repairs import (
    create_missing_ui_issue,
    create_tracker_issue,
    update_mesh_device_db_failure_issue,
)

# endregion


_LOGGER: Logger = Logger(logging.getLogger(__name__))


def _index_entities[T](
    entities: Iterable[T],
    key_fn: Callable[[T], str | None],
) -> dict[str, T]:
    """Index entities by ID, keeping the first entity for duplicate IDs.

    :param entities: Entities to index.
    :param key_fn: Function that returns an entity's ID, or None if it has no ID.
    :returns: A dictionary mapping each ID to its first entity.
    """
    indexed: dict[str, T] = {}
    for entity in entities:
        if (key := key_fn(entity)) is not None:
            indexed.setdefault(key, entity)
    return indexed


@dataclass
class LinksysVelopRuntimeData:
    """Runtime data for the ConfigEntry."""

    api: Mesh
    coordinator_general: LinksysVelopGeneralDataUpdateCoordinator
    blocking_tasks: set[str] = field(default_factory=set)
    coordinator_device_tracker: (
        LinksysVelopDeviceTrackerDataUpdateCoordinator | None
    ) = None
    speedtest_data: SpeedtestResult | None = None
    # keep the finished result until the mesh catches up
    speedtest_latest_complete: SpeedtestResult | None = None
    # track whether a test started here is still running
    speedtest_running: bool = False


type LinksysVelopConfigEntry = ConfigEntry[LinksysVelopRuntimeData]


async def _safe_api_call[T](
    api_func: Callable[[], Awaitable[T]],
    timeout_key: tuple[str, float],
    config_entry: LinksysVelopConfigEntry,
) -> T:
    """Call the mesh API and translate errors for Home Assistant.

    :param api_func: Callable to execute against the mesh.
    :param timeout_key: Timeout option name and its default value.
    :param config_entry: Config entry containing the timeout option.
    :returns: Response from the mesh.
    """

    try:
        return await api_func()
    except (MeshConnectionError, MeshTimeoutError) as exc:
        _LOGGER.warning(
            CoordinatorTimeout(
                translation_domain=DOMAIN,
                translation_key="coordinator_timeout",
                translation_placeholders={
                    "current_timeout": config_entry.options.get(
                        timeout_key[0], timeout_key[1]
                    )
                },
            )
        )
        raise UpdateFailed(exc) from exc
    except MeshInvalidCredentials as exc:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="failed_login",
        ) from exc
    except MeshException:
        raise
    except Exception as exc:
        _LOGGER.warning(
            GeneralException(
                translation_domain=DOMAIN,
                translation_key="general",
                translation_placeholders={
                    "exc_type": type(exc).__name__,
                    "exc_msg": str(exc),
                },
            )
        )
        raise UpdateFailed(exc) from exc


class BlockingTasks(StrEnum):
    """Representation of tasks that could cause a delay in response from the Mesh."""

    CHANNEL_SCAN = "Channel Scan"
    REBOOT = "Reboot"


class LinksysVelopDataUpdateCoordinator(DataUpdateCoordinator):
    """Base class for the update coordinators."""

    config_entry: LinksysVelopConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        *,
        config_entry: LinksysVelopConfigEntry,
        api: Mesh,
        name: str,
        update_interval_secs: float,
    ) -> None:
        """Initialise."""

        self.api: Mesh = api

        super().__init__(
            hass,
            logger,
            config_entry=config_entry,
            name=name,
            update_interval=timedelta(seconds=update_interval_secs),
        )

    def _delay_run(self) -> bool:
        """Return True if the request to the mesh should be delayed."""

        if self.config_entry.runtime_data.blocking_tasks:
            exc: BlockingTaskRunning = BlockingTaskRunning(
                translation_domain=DOMAIN,
                translation_key="intensive_task",
                translation_placeholders={
                    "coordinator_name": self.__class__.__name__,
                    "tasks": ",".join(self.config_entry.runtime_data.blocking_tasks),
                },
            )
            _LOGGER.warning(exc)
            return True

        return False


class LinksysVelopDeviceTrackerDataUpdateCoordinator(LinksysVelopDataUpdateCoordinator):
    """Class for retrieving device tracker information from the mesh."""

    data: tuple[DeviceEntity, ...] | None

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        *,
        config_entry: ConfigEntry[LinksysVelopRuntimeData],
        api: Mesh,
        name: str,
    ) -> None:
        """Initialise."""

        # retrieve the configured scan interval
        update_interval_secs: float = float(
            config_entry.options.get(
                CONF_SCAN_INTERVAL_DEVICE_TRACKER, DEF_SCAN_INTERVAL_DEVICE_TRACKER
            )
        )

        super().__init__(
            hass,
            logger,
            config_entry=config_entry,
            api=api,
            name=name,
            update_interval_secs=update_interval_secs,
        )
        self._initial_data: tuple[DeviceEntity, ...] | None = None
        # cache id lookups and track the tuple they were built from
        self._devices_by_id: dict[str, DeviceEntity] = {}
        self._indexed_data: tuple[DeviceEntity, ...] | None = None

    def get_device_by_id(self, device_id: str) -> DeviceEntity | None:
        """Find a tracked device by its exact ID.

        :param device_id: ID of the tracked device.
        :returns: The matching device, or None if it is not in the current data.
        """
        data = self.data
        if data is None:
            return None
        # a replacement tuple means the cached lookup needs rebuilding
        if data is not self._indexed_data:
            self._devices_by_id = _index_entities(
                data, lambda device: device.unique_id.value
            )
            self._indexed_data = data
        return self._devices_by_id.get(device_id)

    @override
    async def _async_setup(self) -> None:
        """Prepare tracker data from the initial mesh snapshot."""
        mesh_data = self.config_entry.runtime_data.coordinator_general.data
        if mesh_data is None:
            raise UpdateFailed("Initial mesh snapshot is unavailable")

        tracked_ids = set(self.config_entry.options.get(CONF_DEVICE_TRACKERS, []))
        self._initial_data = tuple(
            device
            for device in mesh_data.devices
            if device.unique_id.value in tracked_ids
        )

    async def _async_get_device_tracker_data(self) -> tuple[DeviceEntity, ...] | None:
        """Get the device tracker information from the mesh.

        :returns: Device details from the mesh for the configured devices.
        """

        if self._delay_run():
            return self.data

        # retrieve the velop ids of the enabled device trackers
        tracked_ids = tuple(self.async_contexts())

        try:
            devices = await _safe_api_call(
                lambda: self.api.async_get_devices(tracked_ids),
                (CONF_API_REQUEST_TIMEOUT, DEF_API_REQUEST_TIMEOUT),
                self.config_entry,
            )
        except MeshDeviceNotFoundResponse as exc:
            handle_missing_trackers(self.hass, self.config_entry, exc.missing)
            update_mesh_device_db_failure_issue(
                self.hass, self.config_entry, "device_tracker", failed=False
            )
            return exc.found
        except MeshDeviceDbFailure as exc:
            update_mesh_device_db_failure_issue(
                self.hass, self.config_entry, "device_tracker", failed=True
            )
            raise UpdateFailed("Mesh reported a device database failure") from exc
        except MeshException as exc:
            raise UpdateFailed(type(exc).__name__) from exc

        update_mesh_device_db_failure_issue(
            self.hass, self.config_entry, "device_tracker", failed=False
        )
        return devices

    @override
    async def _async_update_data(self) -> tuple[DeviceEntity, ...] | None:

        # use the seeded data if it is available
        if self._initial_data is not None:
            initial_data = self._initial_data
            self._initial_data = None
            self._devices_by_id = _index_entities(
                initial_data, lambda device: device.unique_id.value
            )
            self._indexed_data = initial_data
            return initial_data

        # retrieve data from the mesh
        data = await self._async_get_device_tracker_data()
        self._devices_by_id = _index_entities(
            data or (), lambda device: device.unique_id.value
        )
        self._indexed_data = data
        return data


class LinksysVelopGeneralDataUpdateCoordinator(LinksysVelopDataUpdateCoordinator):
    """Class for retrieving data about the mesh."""

    data: MeshSnapshot | None

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        *,
        config_entry: ConfigEntry[LinksysVelopRuntimeData],
        api: Mesh,
        name: str,
    ) -> None:
        """Initialise."""

        # retrieve the configured scan interval
        update_interval_secs: float = float(
            config_entry.options.get(CONF_SCAN_INTERVAL, DEF_SCAN_INTERVAL)
        )

        super().__init__(
            hass,
            logger,
            config_entry=config_entry,
            api=api,
            name=name,
            update_interval_secs=update_interval_secs,
        )

        # cache the configured events
        self._configured_events: list[str] = self.config_entry.options.get(
            CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
        )

        # data from setup, acts as a flag - reset after it is used
        self._setup_data: MeshSnapshot | None = None

        self._devices_by_id: dict[str, DeviceEntity] = {}
        self._nodes_by_id: dict[str, NodeEntity] = {}
        self._indexed_mesh_data: MeshSnapshot | None = None

        # remember which device is shown by the placeholder
        self.selected_placeholder_velop_id: str | None = None

        # devices that we're waiting on an IP for before sending an event
        self._waiting_for_ip: set[str] = set()

    def get_device_by_id(self, device_id: str) -> DeviceEntity | None:
        """Find a device by its exact ID.

        :param device_id: ID of the device.
        :returns: The matching device, or None if it is not in the current mesh data.
        """
        if self.data is None:
            return None
        self._ensure_mesh_indexes()
        return self._devices_by_id.get(device_id)

    def get_node_by_id(self, node_id: str) -> NodeEntity | None:
        """Find a node by its exact ID.

        :param node_id: ID of the node.
        :returns: The matching node, or None if it is not in the current mesh data.
        """
        if self.data is None:
            return None
        self._ensure_mesh_indexes()
        return self._nodes_by_id.get(node_id)

    def _ensure_mesh_indexes(self) -> None:
        """Refresh indexes if coordinator data changed outside a poll.

        :returns: None.
        """
        mesh_data = self.data
        if mesh_data is None or mesh_data is self._indexed_mesh_data:
            return

        self._devices_by_id = _index_entities(
            mesh_data.devices, lambda device: device.unique_id.value
        )
        self._nodes_by_id = _index_entities(
            mesh_data.nodes, lambda node: node.unique_id.value
        )
        self._indexed_mesh_data = mesh_data

    @callback
    def async_set_placeholder_device(self, velop_id: str | None) -> None:
        """Set the device shown by the placeholder and update its entities.

        :param velop_id: The mesh device ID, or None to clear the selection.
        """
        self.selected_placeholder_velop_id = velop_id
        self.async_update_listeners()

    def _dispatch_new_entities(
        self,
        mesh_data: MeshSnapshot,
        prev_node_serials: set[str],
        cur_node_serials: set[str],
        prev_device_ids: set[str],
        cur_device_ids: set[str],
        *,
        nodes_by_serial: dict[str, NodeEntity] | None = None,
        devices_by_id: dict[str, DeviceEntity] | None = None,
    ) -> None:
        """Dispatch events for newly discovered nodes and devices.

        :param mesh_data: recently polled and current data.
        :param prev_node_serials: previously gathered node serial numbers.
        :param cur_node_serials: current nodes serial numbers
        :param prev_device_ids: previously gathered device unique IDs.
        :param cur_device_ids: current device unique IDs.
        :param nodes_by_serial: current nodes indexed by serial number.
        :param devices_by_id: current devices indexed by unique ID.
        """
        if nodes_by_serial is None:
            nodes_by_serial = _index_entities(
                mesh_data.nodes, lambda node: node.serial.value
            )
        if devices_by_id is None:
            devices_by_id = _index_entities(
                mesh_data.devices, lambda device: device.unique_id.value
            )

        # new nodes
        if (
            EventSubTypes.NEW_NODE_FOUND.value in self._configured_events
            and prev_node_serials
        ):
            for serial in cur_node_serials - prev_node_serials:
                if node_info := nodes_by_serial.get(serial):
                    async_dispatcher_send(
                        self.hass,
                        get_event_signal(
                            self.config_entry.entry_id, EventSubTypes.NEW_NODE_FOUND
                        ),
                        node_info,
                    )

        # new devices
        if (
            EventSubTypes.NEW_DEVICE_FOUND.value in self._configured_events
            and prev_device_ids
        ):
            new_ids = (cur_device_ids - prev_device_ids).union(self._waiting_for_ip)
            for dev_id in new_ids:
                if device_info := devices_by_id.get(dev_id):
                    has_ip = any(adi.ip or adi.ipv6 for adi in device_info.adapter_info)
                    wait_for_ip_enabled = self.config_entry.options.get(
                        CONF_EVENTS_WAIT_IP, DEF_EVENTS_WAIT_IP
                    )

                    if wait_for_ip_enabled and not has_ip:
                        self._waiting_for_ip.add(dev_id)
                    else:
                        self._waiting_for_ip.discard(dev_id)
                        async_dispatcher_send(
                            self.hass,
                            get_event_signal(
                                self.config_entry.entry_id,
                                EventSubTypes.NEW_DEVICE_FOUND,
                            ),
                            device_info,
                        )

    def _handle_missing_nodes(
        self,
        prev_serials: set[str],
        cur_serials: set[str],
        device_registry: DeviceRegistry,
    ) -> None:
        """Clean up registry entries for nodes that have disappeared from the mesh.

        :param prev_serials: serial numbers from the previous data.
        :param cur_serials: serial numbers from the current data.
        :param device_registry: `DeviceRegistry` object that should be updated.
        """
        for serial in prev_serials - cur_serials:
            dr_device = get_registry_device(
                self.hass, serial, self.config_entry.entry_id
            )
            if dr_device:
                device_registry.async_update_device(
                    device_id=dr_device.id,
                    remove_config_entry_id=self.config_entry.entry_id,
                )

    def _sync_node_attributes(
        self,
        prev_nodes: tuple[NodeEntity, ...],
        nodes_by_serial: dict[str, NodeEntity],
        device_registry: DeviceRegistry,
    ):
        """Update attributes for existing nodes.

        :param prev_nodes: `NodeEntity` objects from the previous data.
        :param nodes_by_serial: current nodes indexed by serial number.
        :param device_regiastry: `DeviceRegistry` object that should be updated.
        """
        for prev_node in prev_nodes:
            serial = prev_node.serial.value
            if not serial:
                continue

            dr_node = get_registry_device(self.hass, serial, self.config_entry.entry_id)
            curr_node = nodes_by_serial.get(serial)
            if not dr_node or not curr_node:
                continue

            updates = {}

            # IP -> config_url
            if curr_node.type.value == NodeType.SECONDARY:
                cur_ip = next(
                    (adi.ip for adi in curr_node.adapter_info if adi.primary), None
                )
                prev_ip = next(
                    (adi.ip for adi in prev_node.adapter_info if adi.primary), None
                )
                if cur_ip and cur_ip != prev_ip:
                    updates["configuration_url"] = f"http://{cur_ip}/ca"

            # name
            if curr_node.name.value != prev_node.name.value:
                updates["name"] = curr_node.name.value

            # via device (parent)
            if curr_node.type.value == NodeType.SECONDARY:
                parent = curr_node.parent.value
                if parent and parent.serial.value:
                    parent_dr = get_registry_device(
                        self.hass, parent.serial.value, self.config_entry.entry_id
                    )
                    if parent_dr and dr_node.via_device_id != parent_dr.id:
                        updates["via_device_id"] = parent_dr.id

            if updates:
                _LOGGER.debug("Updating attributes for %s: %s", prev_node.name, updates)
                device_registry.async_update_device(dr_node.id, **updates)

    def _sync_ui_devices(
        self,
        device_registry: DeviceRegistry,
        devices_by_id: dict[str, DeviceEntity],
    ) -> None:
        """Synchronise UI device names and parent nodes, and handle missing devices.

        :param device_registry: `DeviceRegistry` object that should be updated.
        :param devices_by_id: current devices indexed by unique ID.
        """
        ui_devices = self.config_entry.options.get(CONF_UI_DEVICES, [])
        placeholder_id = self.config_entry.data.get(CONF_UI_PLACEHOLDER_DEVICE_ID)

        for ui_id in ui_devices:
            if ui_id == placeholder_id:
                continue

            dr_ui_device = get_registry_device(
                self.hass, ui_id, self.config_entry.entry_id
            )
            cur_ui_entity = devices_by_id.get(ui_id)

            # device exists in mesh and registry -> update name and parent if changed
            if cur_ui_entity and dr_ui_device:
                updates = {}

                # name
                if cur_ui_entity.name.value != dr_ui_device.name:
                    updates["name"] = cur_ui_entity.name.value

                # via device (parent)
                parent = cur_ui_entity.parent.value
                if parent and parent.serial.value:
                    parent_dr = get_registry_device(
                        self.hass, parent.serial.value, self.config_entry.entry_id
                    )
                    if parent_dr and dr_ui_device.via_device_id != parent_dr.id:
                        updates["via_device_id"] = parent_dr.id

                if updates:
                    _LOGGER.debug(
                        "Updating attributes for %s: %s",
                        cur_ui_entity.name,
                        updates,
                    )
                    device_registry.async_update_device(dr_ui_device.id, **updates)

            # device is missing from current mesh data
            elif ui_id not in devices_by_id:
                if dr_ui_device:
                    create_missing_ui_issue(
                        self.hass, self.config_entry, dr_ui_device, ui_id
                    )
                else:
                    remove_ui_device_from_options(self.hass, self.config_entry, ui_id)

    async def _async_get_mesh_data(self) -> MeshSnapshot | None:
        """Get all data from the mesh and sync states with Home Assistant.

        :returns: Snapshot of the current mesh data. `None` if it hasn't been initialised yet.
        """

        if self._delay_run():
            return self.data

        # index previous details for comparison
        prev_mesh: MeshSnapshot | None = (
            self.data if isinstance(self.data, MeshSnapshot) else None
        )
        prev_nodes = prev_mesh.nodes if prev_mesh else ()
        prev_node_serials = {n.serial.value for n in prev_nodes if n.serial.value}
        prev_device_ids = (
            {d.unique_id.value for d in prev_mesh.devices if d.unique_id.value}
            if prev_mesh
            else set()
        )

        if self._setup_data:
            # use the cached data
            mesh_data = self._setup_data
            self._setup_data = None  # reset the cache, we don't need it anymore
        else:
            # gather details as per normal
            try:
                mesh_data = await _safe_api_call(
                    self.api.async_refresh,
                    (CONF_API_REQUEST_TIMEOUT, DEF_API_REQUEST_TIMEOUT),
                    self.config_entry,
                )
            except MeshDeviceDbFailure as exc:
                update_mesh_device_db_failure_issue(
                    self.hass, self.config_entry, "general", failed=True
                )
                raise UpdateFailed(
                    "Mesh reported a device database failure"
                ) from exc
            except MeshException as exc:
                raise UpdateFailed(type(exc).__name__) from exc

        update_mesh_device_db_failure_issue(
            self.hass, self.config_entry, "general", failed=False
        )

        # index the current details for comparison
        nodes_by_id = _index_entities(
            mesh_data.nodes, lambda node: node.unique_id.value
        )
        nodes_by_serial = _index_entities(
            mesh_data.nodes, lambda node: node.serial.value
        )
        devices_by_id = _index_entities(
            mesh_data.devices, lambda device: device.unique_id.value
        )
        cur_node_serials = {serial for serial in nodes_by_serial if serial}
        cur_device_ids = {device_id for device_id in devices_by_id if device_id}

        # sync the data
        device_registry = dr.async_get(self.hass)
        self._sync_node_attributes(prev_nodes, nodes_by_serial, device_registry)
        self._sync_ui_devices(device_registry, devices_by_id)
        self._handle_missing_nodes(prev_node_serials, cur_node_serials, device_registry)
        self._dispatch_new_entities(
            mesh_data,
            prev_node_serials,
            cur_node_serials,
            prev_device_ids,
            cur_device_ids,
            nodes_by_serial=nodes_by_serial,
            devices_by_id=devices_by_id,
        )

        self._devices_by_id = devices_by_id
        self._nodes_by_id = nodes_by_id
        self._indexed_mesh_data = mesh_data
        return mesh_data

    async def _async_setup(self) -> None:
        """Set up the coordinator."""

        try:
            self._setup_data = await _safe_api_call(
                self.api.async_authenticate_and_refresh,
                (CONF_API_REQUEST_TIMEOUT, DEF_API_REQUEST_TIMEOUT),
                self.config_entry,
            )
        except MeshAdminAccountLocked as exc:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="admin_account_locked",
            ) from exc
        except MeshNodeNotPrimary as exc:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="node_not_primary",
            ) from exc
        except MeshDeviceDbFailure as exc:
            update_mesh_device_db_failure_issue(
                self.hass, self.config_entry, "general", failed=True
            )
            raise UpdateFailed("Mesh reported a device database failure") from exc
        except MeshException as exc:
            raise UpdateFailed(type(exc).__name__) from exc

    @override
    async def _async_update_data(self) -> MeshSnapshot | None:

        mesh_data = await self._async_get_mesh_data()
        cached_result = self.config_entry.runtime_data.speedtest_latest_complete
        if mesh_data is not None and cached_result is not None:
            snapshot_result = mesh_data.speedtest_latest_complete.value
            # once the mesh has this result or a newer one, use its data instead
            if (
                snapshot_result is not None
                and snapshot_result.timestamp >= cached_result.timestamp
            ):
                self.config_entry.runtime_data.speedtest_latest_complete = None
        return mesh_data


def handle_missing_trackers(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    missing_ids: tuple[str, ...],
) -> None:
    """Create repairs or remove unregistered trackers missing from the mesh."""
    entity_registry = er.async_get(hass)
    config_entities = er.async_entries_for_config_entry(
        entity_registry, config_entry.entry_id
    )

    for tracker_id in missing_ids:
        unique_id = generate_unique_id(config_entry.entry_id, tracker_id)
        entity = next((e for e in config_entities if e.unique_id == unique_id), None)

        if entity:
            create_tracker_issue(hass, config_entry, entity, tracker_id)
        else:
            remove_tracker_from_options(hass, config_entry, tracker_id)


def remove_tracker_from_options(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry, tracker_id: str
) -> None:
    """Remove a missing tracker from the config entry options.

    :param hass: Home Assistant root object.
    :param config_entry: Config entry to remove the UI device from.
    :param tracker_id: ID of the tracker to remove.
    """
    options = {**config_entry.options}
    trackers = list(options.get(CONF_DEVICE_TRACKERS, []))

    if tracker_id in trackers:
        trackers.remove(tracker_id)
        options[CONF_DEVICE_TRACKERS] = trackers
        hass.config_entries.async_update_entry(config_entry, options=options)


def remove_ui_device_from_options(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry, ui_id: str
) -> None:
    """Remove a device from the config options if it no longer exists in the registry.

    :param hass: Home Assistant root object.
    :param config_entry: Config entry to remove the UI device from.
    :param ui_id: ID of the device to remove.
    """
    options = {**config_entry.options}
    ui_list = options.get(CONF_UI_DEVICES, [])
    if ui_id in ui_list:
        ui_list.remove(ui_id)
        hass.config_entries.async_update_entry(config_entry, options=options)
