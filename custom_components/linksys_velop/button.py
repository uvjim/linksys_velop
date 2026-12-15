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
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyvelop.mesh import SpeedtestResult
from pyvelop.mesh_entity import DeviceEntity, NodeEntity

from .const import (
    CONF_ALLOW_MESH_REBOOT,
    CONF_EVENTS_OPTIONS,
    CONF_UI_DEVICES,
    DEF_ALLOW_MESH_REBOOT,
    DEF_EVENTS_OPTIONS,
    DOMAIN,
    SIGNAL_UI_PLACEHOLDER_DEVICE_UPDATE,
    EventSubTypes,
)
from .coordinator import (
    BlockingTasks,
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
    is_secondary_node,
    should_create_entity,
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))
CAP_REBOOT: str = "REBOOT"


@dataclass(frozen=True, kw_only=True)
class LinksysVelopButtonEntityDescription(
    LinksysVelopEntityDescription, ButtonEntityDescription
):
    """Describes Velop button entity."""

    name: str = field()
    press_fn: Callable[
        [LinksysVelopDataUpdateCoordinatorMultiUse, TargetEntityType],
        Awaitable[None],
    ]


async def async_delete_device(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    device: TargetEntityType,
) -> None:
    """Delete the device.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param device: The mesh device entity to be deleted.
    """
    if not isinstance(device, DeviceEntity):
        return

    await device.async_delete()
    async_dispatcher_send(coordinator.hass, SIGNAL_UI_PLACEHOLDER_DEVICE_UPDATE, None)
    await coordinator.async_force_refresh(CoordinatorTimers.MESH)


async def async_restart_node(
    _: LinksysVelopDataUpdateCoordinatorMultiUse,
    node: TargetEntityType,
) -> None:
    """Restart the node.

    :param _: Unused data update coordinator used to refresh the mesh state.
    :param node: The mesh node entity to be restarted.
    """

    if not isinstance(node, NodeEntity):
        return

    await node.async_reboot()


async def async_restart_primary_node(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    _: TargetEntityType,
) -> None:
    """Restart the primary node.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    """

    config_entry: LinksysVelopConfigEntry = coordinator.config_entry

    # region #-- flag as rebooting and send event --#
    config_entry.runtime_data.blocking_tasks.add(BlockingTasks.REBOOT)
    if EventSubTypes.MESH_REBOOTING.value in config_entry.options.get(
        CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
    ):
        async_dispatcher_send(
            coordinator.hass,
            f"{DOMAIN}_{EventSubTypes.MESH_REBOOTING.value}",
        )
    # endregion

    try:
        await coordinator.api.async_reboot_mesh(True)
    finally:
        if EventSubTypes.MESH_REBOOTED.value in config_entry.options.get(
            CONF_EVENTS_OPTIONS, DEF_EVENTS_OPTIONS
        ):
            async_dispatcher_send(
                coordinator.hass,
                f"{DOMAIN}_{EventSubTypes.MESH_REBOOTED.value}",
            )
        config_entry.runtime_data.blocking_tasks.remove(BlockingTasks.REBOOT)


async def async_start_channel_scan(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    _: TargetEntityType,
) -> None:
    """Start the channel scan.

    Responsible for flagging the bocking task and waiting for the channel scan to finish.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    """

    # flag as an intensive task running
    coordinator.config_entry.runtime_data.blocking_tasks.add(BlockingTasks.CHANNEL_SCAN)
    # force refresh so the state is picked up - it'll be rejected but the binary sensor should change status
    await coordinator.async_force_refresh(CoordinatorTimers.MESH)

    # start the channel scan
    await coordinator.api.async_start_channel_scan()

    # region #-- wait for the channel scan to finish --#
    try:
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
        await coordinator.async_force_refresh(CoordinatorTimers.MESH)

    # endregion


async def async_start_check_for_updates(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    _: TargetEntityType,
) -> None:
    """Start checking for updates.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    """

    await coordinator.api.async_check_for_updates()


async def async_start_speedtest(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    _: TargetEntityType,
) -> None:
    """Start a Speedtest.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target entity type.
    """

    def _handle_updates(progress: SpeedtestResult) -> None:
        """Update the speedtest data in the runtime."""

        coordinator.config_entry.runtime_data.speedtest_data = progress
        coordinator.async_update_listeners()

    await coordinator.api.async_start_speedtest(
        wait=True, callback_func=_handle_updates
    )

    results: tuple[SpeedtestResult, ...] = (
        await coordinator.api.async_get_speedtest_results(only_completed=True)
    )
    coordinator.config_entry.runtime_data.speedtest_data = max(
        results,
        key=lambda result: result.timestamp,
        default=None,
    )
    coordinator.config_entry.runtime_data.speedtest_data = None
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
            "DELETE_DEVICE": (
                LinksysVelopButtonEntityDescription(
                    availability_fn=lambda target: (
                        not target.status.value
                        if isinstance(target, DeviceEntity)
                        else True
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


class LinksysVelopButtonEntity(ButtonEntity):
    """Base class representing a button entity."""

    entity_description: LinksysVelopButtonEntityDescription
    _entity_domain: str = ENTITY_DOMAIN


class LinksysVelopButtonMultiUseEntity(
    LinksysVelopButtonEntity, LinksysVelopMultiUseEntity
):
    """Linksys Velop button that uses the multi use DataUpdateCoordinator."""

    @override
    async def async_press(self) -> None:

        await self.entity_description.press_fn(self.coordinator, self._get_target())


type LinksysVelopButtonCoordinatorEntity = LinksysVelopButtonMultiUseEntity


def _plan_static_entities(
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
) -> EntityPlan[LinksysVelopButtonEntityDescription]:
    """Plan device and mesh buttons.

    :param coordinator: The data update coordinator.
    :returns: The buttons to create and remove.
    """
    config = coordinator.config_entry
    mesh = coordinator.data.mesh
    plans = [
        build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=device_id,
            scope=EntityType.DEVICE,
            descriptions=ENTITIES,
            is_supported=lambda capability: True,
            can_create=lambda description: True,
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
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    node_ids: set[str],
) -> EntityPlan[LinksysVelopButtonEntityDescription]:
    """Plan buttons for the selected nodes.

    :param coordinator: The data update coordinator.
    :param node_ids: The node IDs to plan.
    :returns: The buttons to create and remove.
    """
    mesh = coordinator.data.mesh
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
    coordinator: LinksysVelopDataUpdateCoordinatorMultiUse,
    plan: EntityPlan[LinksysVelopButtonEntityDescription],
) -> tuple[LinksysVelopButtonCoordinatorEntity, ...]:
    """Create buttons from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The buttons to create.
    :returns: The planned buttons.
    """
    return tuple(
        LinksysVelopButtonMultiUseEntity(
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
