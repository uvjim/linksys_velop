"""Select entities for Linksys Velop."""

# region #-- imports --#
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, override

from homeassistant.components.select import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.translation import async_translate_state
from pyvelop.mesh import MeshSnapshot, ScheduledRebootInterval
from pyvelop.mesh_entity import EMPTY_NAME, AdapterInfo, DeviceEntity, UiType

from .const import (
    CONF_NODE_IMAGES,
    CONF_UI_DEVICES,
    CONF_UI_PLACEHOLDER_DEVICE_ID,
    DOMAIN,
)
from .coordinator import (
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
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
from .helpers import generate_unique_id
from .logger import Logger

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))


@dataclass(frozen=True, kw_only=True)
class LinksysVelopSelectEntityDescription(
    LinksysVelopEntityDescription, SelectEntityDescription
):
    """Describes Velop select entity."""

    name: str = field()
    options_fn: (
        Callable[[LinksysVelopGeneralDataUpdateCoordinator], Iterable[str]] | None
    ) = None
    pic_fn: (
        Callable[
            [LinksysVelopGeneralDataUpdateCoordinator, TargetEntityType], str | None
        ]
        | None
    ) = None
    set_fn: (
        Callable[
            [LinksysVelopGeneralDataUpdateCoordinator, TargetEntityType, str],
            Awaitable[None],
        ]
        | None
    ) = None
    value_fn: Callable[[MeshSnapshot, str | None], str | None] | None = None


def get_current_reboot_schedule(mesh: MeshSnapshot, *args) -> str | None:
    """Retrieve the current reboot schedule for display in the select entity."""

    if mesh.scheduled_reboot_enabled:
        ret = (
            mesh.scheduled_reboot_interval.value.lower()
            if mesh.scheduled_reboot_interval.value is not None
            else None
        )
    else:
        ret = "off"

    return ret


def get_placeholder_device_options_from_mesh(
    mesh_data: MeshSnapshot | None,
) -> Mapping[str, str]:
    """Retrieve the list of device options available for the placeholder device.

    :param mesh_data: Current `MeshSnapshot` for determining available devices.
    :returns: Mapping containing the unique IDs and display names.
    """
    if mesh_data is None:
        return {}

    ret: dict[str, str] = {}

    for device in mesh_data.devices:
        adi: AdapterInfo | None = next(iter(device.adapter_info), None)
        name: str = (
            device.name.value
            if device.name != EMPTY_NAME
            else f"{device.name} ({adi.ip if adi is not None and device.status else device.unique_id})"
        )
        if device.unique_id.value is not None:
            ret[device.unique_id.value] = name

    return ret


def get_placeholder_device_options(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
) -> Mapping[str, str]:
    """Retrieve the placeholder device options for a coordinator.

    :param coordinator: The coordinator containing the current mesh snapshot.
    :returns: Mapping containing the unique IDs and display names.
    """
    return get_placeholder_device_options_from_mesh(coordinator.data)


def get_current_placeholder_device(
    mesh: MeshSnapshot, velop_id: str | None
) -> str | None:
    """Retrieve the selected placeholder device's display name.

    :param mesh: Current mesh snapshot.
    :param velop_id: Selected mesh device ID.
    :returns: The display name for the selected device, if available.
    """
    if velop_id is None:
        return None

    return get_placeholder_device_options_from_mesh(mesh).get(velop_id)


def get_device_icon(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    target: TargetEntityType,
) -> str | None:
    """Retrieve the path to the icon to show for target.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param target: The mesh entity to retrieve the icon for.
    :returns: Path to the icon.
    """

    if not isinstance(target, DeviceEntity):
        return

    prefix: str = coordinator.config_entry.options.get(CONF_NODE_IMAGES, "")
    if not prefix:
        return

    return f"{prefix.rstrip('/').strip()}/{target.ui_type}.png"


def get_device_icon_options(
    hass: HomeAssistant, translation_key: str
) -> Mapping[str, str]:
    """Retrieve a case-insensitive sorted mapping of device icon options.

    :param hass: The Home Assistant core instance.
    :return: A dictionary mapping device types to their translated labels, sorted alphabetically by label.
    """
    options = {
        member.value: async_translate_state(
            hass=hass,
            state=member.value,
            domain=ENTITY_DOMAIN,
            platform=DOMAIN,
            translation_key=translation_key,
            device_class=None,
        )
        for member in UiType
    }

    return dict(sorted(options.items(), key=lambda item: item[1].lower()))


async def async_update_device_icon(
    _: LinksysVelopGeneralDataUpdateCoordinator,
    target: TargetEntityType,
    option: str,
) -> None:
    """Set the new UI type/icon for the device.

    :param _: Unused data update coordinator used to refresh the mesh state.
    :param target: Device to update the icon for.
    :param option: the currently selected reboot option.
    """

    if not isinstance(target, DeviceEntity):
        return

    ui_type: UiType = UiType(option)
    await target.async_set_icon(ui_type)


async def async_update_reboot_schedule(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    _: TargetEntityType,
    option: str,
) -> None:
    """Set the reboot schedule on the mesh.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused target.
    :param option: the currently selected reboot option.
    """

    if option == "off":
        await coordinator.api.async_set_scheduled_reboot_state(False)
    else:
        await coordinator.api.async_set_scheduled_reboot_interval(
            ScheduledRebootInterval(option.title())
        )


async def async_update_placeholder_device(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    target: TargetEntityType,
    option: str,
) -> None:
    """Calculate and update the placeholder device ID.

    :param coordinator: The data update coordinator used to refresh the mesh state.
    :param _: Unused `DeviceEntity` currently in use by the placeholder.
    :param option: Currently selected option.
    """

    if not coordinator.data:
        return

    # extract the actual name/ID from the option string
    match_on = (
        option.split("(")[1].strip(")")
        if option.startswith(f"{EMPTY_NAME} (")
        else option
    )
    match_on_lower = match_on.lower()

    # find the first device that matches the search criteria
    velop_id = None
    for dev in coordinator.data.devices:
        match_against = [dev.name.lower()]

        # append IP if we are in "Empty Name" mode and device has an IP
        if option.startswith(f"{EMPTY_NAME} (") and dev.status:
            adi = next(iter(dev.adapter_info), None)
            if adi and adi.ip:
                match_against.append(adi.ip)

        if match_on == dev.unique_id.value or match_on_lower in match_against:
            velop_id = dev.unique_id.value
            break

    if velop_id:
        coordinator.async_set_placeholder_device(velop_id)


ENTITIES: Mapping[str, tuple[LinksysVelopSelectEntityDescription, ...]] = (
    MappingProxyType(
        {
            "scheduled_reboot_interval": (
                LinksysVelopSelectEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    key="",
                    name="Scheduled Reboot",
                    options_fn=lambda _: list(
                        map(
                            str.lower,
                            ["off"] + list(map(str, ScheduledRebootInterval)),
                        )
                    ),
                    set_fn=async_update_reboot_schedule,
                    target_type=EntityType.MESH,
                    translation_key="mesh_scheduled_reboot",
                    value_fn=get_current_reboot_schedule,
                ),
            ),
            "ui_type": (
                LinksysVelopSelectEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    key="ui_type",
                    name="Icon",
                    options_fn=lambda coordinator: get_device_icon_options(
                        coordinator.hass, "ui_type"
                    ),
                    pic_fn=get_device_icon,
                    set_fn=async_update_device_icon,
                    target_type=EntityType.DEVICE,
                    translation_key="ui_type",
                ),
            ),
            "placeholder_device": (
                LinksysVelopSelectEntityDescription(
                    entity_category=EntityCategory.CONFIG,
                    key="",
                    name="Devices",
                    options_fn=lambda coordinator: list(
                        get_placeholder_device_options(coordinator).values()
                    ),
                    placeholder_only=True,
                    set_fn=async_update_placeholder_device,
                    target_type=EntityType.DEVICE,
                    translation_key="mesh_devices",
                    value_fn=get_current_placeholder_device,
                ),
            ),
        }
    )
)


class LinksysVelopSelectEntity(LinksysVelopGeneralCoordinatorEntity, SelectEntity):
    """Linksys Velop select entity."""

    entity_description: LinksysVelopSelectEntityDescription
    _entity_domain: str = ENTITY_DOMAIN

    @property
    @override
    def current_option(self) -> str | None:

        mesh_data = self.coordinator.data
        if mesh_data is None:
            return

        if self.entity_description.value_fn is not None:
            return self.entity_description.value_fn(
                mesh_data,
                (
                    self.coordinator.selected_placeholder_velop_id
                    if self.is_placeholder
                    else None
                ),
            )
        elif self.entity_description.key:
            ret: Any | None = getattr(
                self._get_target(), self.entity_description.key, None
            )
            if ret is not None:
                ret = str(ret)

            return ret

        return self._attr_current_option

    @property
    @override
    def entity_picture(self) -> str | None:

        ret: str | None = None
        if callable(self.entity_description.pic_fn):
            ret = self.entity_description.pic_fn(self.coordinator, self._get_target())

        return ret

    @property
    @override
    def options(self) -> list[str]:

        ret: list[str] = []
        mesh_data = self.coordinator.data
        if mesh_data is None:
            return ret

        if callable(self.entity_description.options_fn):
            ret = list(self.entity_description.options_fn(self.coordinator))
        elif self.entity_description.options is not None:
            ret = self.entity_description.options

        return ret

    @override
    async def async_select_option(self, option: str) -> None:

        # set the current option - redundant in most cases
        self._attr_current_option = option

        # call the appropriate function or the default if none provided
        if callable(self.entity_description.set_fn):
            await self.entity_description.set_fn(
                self.coordinator,
                self._get_target(),
                option,
            )
            # refresh the data
            await self.coordinator.async_refresh()
        else:
            await super().async_select_option(option)


def _plan_static_entities(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
) -> EntityPlan[LinksysVelopSelectEntityDescription]:
    """Plan mesh and device selects.

    :param coordinator: The data update coordinator.
    :returns: The selects to create and remove.
    """
    config = coordinator.config_entry
    mesh = coordinator.data
    if mesh is None:
        return EntityPlan(platform=ENTITY_DOMAIN)

    plans: list[EntityPlan[LinksysVelopSelectEntityDescription]] = []
    placeholder_id = config.data.get(CONF_UI_PLACEHOLDER_DEVICE_ID)
    for device_id in config.options.get(CONF_UI_DEVICES, []):
        plan = build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=device_id,
            scope=EntityType.DEVICE,
            descriptions=ENTITIES,
            is_supported=lambda attr: (
                attr == "placeholder_device" or hasattr(DeviceEntity, attr)
            ),
            can_create=lambda description, device_id=device_id: (
                not description.placeholder_only or device_id == placeholder_id
            ),
        )
        plans.append(plan)

    mesh_plan = build_entity_plan(
        platform=ENTITY_DOMAIN,
        target_id=config.entry_id,
        scope=EntityType.MESH,
        descriptions=ENTITIES,
        is_supported=lambda attr: hasattr(mesh, attr),
        can_create=lambda description: True,
    )
    mesh_plan.remove.update(
        generate_unique_id(config.entry_id, attr)
        for attr, descriptions in ENTITIES.items()
        if len(descriptions) == 1
        and not hasattr(mesh, attr)
        and descriptions[0].target_type is EntityType.MESH
    )
    plans.append(mesh_plan)
    return combine_entity_plans(*plans, platform=ENTITY_DOMAIN)


def _create_planned_entities(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    plan: EntityPlan[LinksysVelopSelectEntityDescription],
) -> tuple[LinksysVelopSelectEntity, ...]:
    """Create selects from a plan.

    :param coordinator: The data update coordinator.
    :param plan: The selects to create.
    :returns: The planned selects.
    """
    return tuple(
        LinksysVelopSelectEntity(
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
    """Initialise select entities.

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
