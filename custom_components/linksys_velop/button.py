"""Button entities for Linksys Velop."""

# region #-- imports --#
import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, override

from homeassistant.components.button import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyvelop.mesh import SpeedtestExitCode, SpeedtestResult
from pyvelop.mesh_entity import DeviceEntity, NodeEntity

from .const import (
    CONF_ALLOW_MESH_REBOOT,
    CONF_EVENTS_OPTIONS,
    CONF_UI_DEVICES,
    CONF_UI_PLACEHOLDER_DEVICE_ID,
    DEF_ALLOW_MESH_REBOOT,
    DEF_EVENTS_OPTIONS,
    EventSubTypes,
)
from .coordinator import (
    BlockingTasks,
    LinksysVelopConfigEntry,
    LinksysVelopGeneralDataUpdateCoordinator,
)
from .entities import (
    EntityPlan,
    EntityType,
    LinksysVelopEntityDescription,
    LinksysVelopGeneralCoordinatorEntity,
    TargetEntityType,
    build_entity_plan,
    combine_entity_plans,
    is_secondary_node,
    should_create_entity,
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
from .helpers import get_event_signal
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))
CAP_CLEAR_PLACEHOLDER_SELECTION: str = "CLEAR_PLACEHOLDER_SELECTION"
CAP_REBOOT: str = "REBOOT"


@dataclass(frozen=True, kw_only=True)
class LinksysVelopButtonEntityDescription(
    LinksysVelopEntityDescription, ButtonEntityDescription
):
    """Describes Velop button entity."""

    name: str = field()
    press_fn: Callable[
        [LinksysVelopGeneralDataUpdateCoordinator, TargetEntityType, bool],
        Awaitable[None],
    ]


async def async_clear_placeholder_selection(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    _device: TargetEntityType,
    is_placeholder: bool,
) -> None:
    """Clear the device selected by the placeholder.

    :param coordinator: The data update coordinator used to update the selection.
    :param _device: Unused device currently selected by the placeholder.
    :param is_placeholder: Whether the placeholder button was pressed.
    """
    if is_placeholder:
        coordinator.async_set_placeholder_device(None)


async def async_delete_device(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    device: TargetEntityType,
    is_placeholder: bool,
) -> None:
    """Delete the device.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param device: The mesh device entity to be deleted.
    :param is_placeholder: Whether the placeholder button was pressed.
    """
    if not isinstance(device, DeviceEntity):
        return

    device_id = device.unique_id.value
    await device.async_delete()

    # only clear the placeholder device if it still has the deleted device selected
    if is_placeholder and coordinator.selected_placeholder_velop_id == device_id:
        coordinator.async_set_placeholder_device(None)

    await coordinator.async_refresh()


async def async_restart_node(
    _: LinksysVelopGeneralDataUpdateCoordinator,
    node: TargetEntityType,
    _is_placeholder: bool,
) -> None:
    """Restart the node.

    :param _: Unused data update coordinator used to refresh the mesh state.
    :param node: The mesh node entity to be restarted.
    :param _is_placeholder: Unused boolean denoting whether the placeholder button was pressed.
    """

    if not isinstance(node, NodeEntity):
        return

    await node.async_reboot()


async def async_restart_primary_node(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    _: TargetEntityType,
    _is_placeholder: bool,
) -> None:
    """Restart the primary node.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    :param _is_placeholder: Unused boolean denoting whether the placeholder button was pressed.
    """

    config_entry: LinksysVelopConfigEntry = coordinator.config_entry

    # region #-- flag as rebooting and send event --#
    config_entry.runtime_data.blocking_tasks.add(BlockingTasks.REBOOT)
    if EventSubTypes.MESH_REBOOTING.value in config_entry.options.get(
        CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
    ):
        async_dispatcher_send(
            coordinator.hass,
            get_event_signal(config_entry.entry_id, EventSubTypes.MESH_REBOOTING),
        )
    # endregion

    try:
        await coordinator.api.async_reboot_mesh(True)
    finally:
        config_entry.runtime_data.blocking_tasks.remove(BlockingTasks.REBOOT)

    if EventSubTypes.MESH_REBOOTED.value in config_entry.options.get(
        CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
    ):
        async_dispatcher_send(
            coordinator.hass,
            get_event_signal(config_entry.entry_id, EventSubTypes.MESH_REBOOTED),
        )


async def async_start_channel_scan(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    _: TargetEntityType,
    _is_placeholder: bool,
) -> None:
    """Start the channel scan.

    Responsible for flagging the blocking task and waiting for the channel scan to finish.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    :param _is_placeholder: Unused boolean denoting whether the placeholder button was pressed.
    """

    # flag as an intensive task running
    coordinator.config_entry.runtime_data.blocking_tasks.add(BlockingTasks.CHANNEL_SCAN)

    try:
        # force refresh so the state is picked up
        await coordinator.async_refresh()

        # start the channel scan
        await coordinator.api.async_start_channel_scan()

        # wait for the channel scan to finish
        while True:
            await asyncio.sleep(2)  # sleep first to let the scan start
            csi: MappingProxyType[str, Any] = (
                await coordinator.api.async_get_channel_scan_info()
            )
            if not csi.get("isRunning", False):
                break
    finally:
        coordinator.config_entry.runtime_data.blocking_tasks.discard(
            BlockingTasks.CHANNEL_SCAN
        )
        await coordinator.async_refresh()


async def async_start_check_for_updates(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    _: TargetEntityType,
    _is_placeholder: bool,
) -> None:
    """Start checking for updates.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    :param _is_placeholder: Unused boolean denoting whether the placeholder button was pressed.
    """

    await coordinator.api.async_check_for_updates()


async def async_start_speedtest(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    _: TargetEntityType,
    _is_placeholder: bool,
) -> None:
    """Start a Speedtest.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    :param _is_placeholder: Unused boolean denoting whether the placeholder button was pressed.
    """

    runtime_data = coordinator.config_entry.runtime_data
    if runtime_data.speedtest_running:
        raise HomeAssistantError("A speedtest is already running")

    def _handle_updates(progress: SpeedtestResult) -> None:
        """Update the speedtest data in the runtime."""

        runtime_data.speedtest_data = progress
        coordinator.async_update_listeners()

    runtime_data.speedtest_running = True
    coordinator.async_update_listeners()
    try:
        result = await coordinator.api.async_start_speedtest(
            wait=True, callback_func=_handle_updates
        )
        if result.exit_code == SpeedtestExitCode.NOT_AVAILABLE:
            raise HomeAssistantError("Speedtest did not return a completed result")
        runtime_data.speedtest_latest_complete = result
    finally:
        runtime_data.speedtest_data = None
        runtime_data.speedtest_running = False
        coordinator.async_update_listeners()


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


ENTITIES: Mapping[str, tuple[LinksysVelopButtonEntityDescription, ...]] = (
    MappingProxyType(
        {
            CAP_CLEAR_PLACEHOLDER_SELECTION: (
                LinksysVelopButtonEntityDescription(
                    availability_fn=lambda target: isinstance(target, DeviceEntity),
                    key="",
                    name="Clear Selection",
                    placeholder_only=True,
                    press_fn=async_clear_placeholder_selection,
                    target_type=EntityType.DEVICE,
                    translation_key="clear_selection",
                ),
            ),
            "DELETE_DEVICE": (
                LinksysVelopButtonEntityDescription(
                    availability_fn=lambda target: (
                        isinstance(target, DeviceEntity)
                        and target.status.value is False
                    ),
                    key="",
                    name="Delete",
                    translation_key="delete",
                    target_type=EntityType.DEVICE,
                    press_fn=async_delete_device,
                ),
            ),
            "REBOOT": (
                LinksysVelopButtonEntityDescription(
                    create_predicate=is_secondary_node,
                    device_class=ButtonDeviceClass.RESTART,
                    key="",
                    name="Reboot",
                    translation_key="reboot",
                    requires_device_online=True,
                    target_type=EntityType.NODE,
                    press_fn=async_restart_node,
                ),
            ),
            "START_CHANNEL_SCAN": (
                LinksysVelopButtonEntityDescription(
                    entity_registry_enabled_default=False,
                    key="",
                    name="Start Channel Scan",
                    translation_key="channel_scan",
                    target_type=EntityType.MESH,
                    press_fn=async_start_channel_scan,
                ),
            ),
            "START_SPEEDTEST": (
                LinksysVelopButtonEntityDescription(
                    entity_registry_enabled_default=False,
                    key="",
                    name="Start Speedtest",
                    translation_key="speedtest",
                    target_type=EntityType.MESH,
                    press_fn=async_start_speedtest,
                ),
            ),
            "UPDATE_FIRMWARE": (
                LinksysVelopButtonEntityDescription(
                    key="",
                    name="Check for Updates",
                    translation_key="check_for_updates",
                    target_type=EntityType.MESH,
                    press_fn=async_start_check_for_updates,
                ),
            ),
        }
    )
)


class LinksysVelopButtonEntity(LinksysVelopGeneralCoordinatorEntity, ButtonEntity):
    """Linksys Velop button that uses the multi use DataUpdateCoordinator."""

    entity_description: LinksysVelopButtonEntityDescription
    _entity_domain: str = ENTITY_DOMAIN

    @override
    async def async_press(self) -> None:

        await self.entity_description.press_fn(
            self.coordinator,
            self._get_target(),
            self.is_placeholder,
        )


def _plan_static_entities(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
) -> EntityPlan[LinksysVelopButtonEntityDescription]:
    """Plan device and mesh buttons.

    :param coordinator: The data update coordinator.
    :returns: The buttons to create and remove.
    """
    config = coordinator.config_entry
    mesh = coordinator.data
    placeholder_id = config.data.get(CONF_UI_PLACEHOLDER_DEVICE_ID)
    plans = [
        build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=device_id,
            scope=EntityType.DEVICE,
            descriptions=ENTITIES,
            is_supported=lambda capability: True,
            can_create=lambda description, device_id=device_id: (
                not description.placeholder_only or device_id == placeholder_id
            ),
        )
        for device_id in config.options.get(CONF_UI_DEVICES, [])
    ]
    if mesh is not None:
        capabilities = mesh.capabilities
        plans.append(
            build_entity_plan(
                platform=ENTITY_DOMAIN,
                target_id=config.entry_id,
                scope=EntityType.MESH,
                descriptions=ENTITIES,
                is_supported=lambda capability: has_capability(
                    capabilities, capability
                ),
                can_create=lambda description: True,
            )
        )
        reboot = LinksysVelopButtonEntityDescription(
            device_class=ButtonDeviceClass.RESTART,
            key="",
            name="Reboot the Whole Mesh",
            translation_key="reboot_mesh",
            target_type=EntityType.MESH,
            press_fn=async_restart_primary_node,
        )
        plans.append(
            build_entity_plan(
                platform=ENTITY_DOMAIN,
                target_id=config.entry_id,
                scope=EntityType.MESH,
                descriptions={CAP_REBOOT: (reboot,)},
                is_supported=lambda capability: has_capability(
                    capabilities, capability
                ),
                can_create=lambda description: config.options.get(
                    CONF_ALLOW_MESH_REBOOT, DEF_ALLOW_MESH_REBOOT
                ),
            )
        )
    return combine_entity_plans(*plans, platform=ENTITY_DOMAIN)


def _plan_node_entities(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    node_ids: set[str],
) -> EntityPlan[LinksysVelopButtonEntityDescription]:
    """Plan buttons for the selected nodes.

    :param coordinator: The data update coordinator.
    :param node_ids: The node IDs to plan.
    :returns: The buttons to create and remove.
    """
    mesh = coordinator.data
    if mesh is None:
        return EntityPlan(platform=ENTITY_DOMAIN)
    capabilities = mesh.capabilities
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
                is_supported=lambda capability: has_capability(
                    capabilities, capability
                ),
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
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    plan: EntityPlan[LinksysVelopButtonEntityDescription],
) -> tuple[LinksysVelopButtonEntity, ...]:
    """Create buttons from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The buttons to create.
    :returns: The planned buttons.
    """
    return tuple(
        LinksysVelopButtonEntity(
            coordinator=coordinator,
            description=description,
            target_id=target_id,
        )
        for target_id, description in plan.create
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Initialise button entities.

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
            plan_node_entities=_plan_node_entities,
            create_entities=_create_planned_entities,
        ),
    )
