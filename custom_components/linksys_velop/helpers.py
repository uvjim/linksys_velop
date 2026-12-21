"""Helpers."""

# region #-- imports --#
import logging
from collections.abc import Iterable, Sequence

from awesomeversion import AwesomeVersion
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.core import __version__ as HA_VERSION
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntry, DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry, RegistryEntry
from homeassistant.loader import Integration, async_get_integration
from homeassistant.util import slugify
from pyvelop.mesh import Mesh
from pyvelop.mesh_entity import DeviceEntity

from .const import DOMAIN, EventSubTypes
from .logger import Logger

# endregion


_LOGGER: Logger = Logger(logging.getLogger(__name__))


def get_event_signal(entry_id: str, event_type: EventSubTypes) -> str:
    """Get the signal name for an event on a particular mesh.

    :param entry_id: The mesh configuration entry ID.
    :param event_type: The type of event.
    :returns: The signal name.
    """
    return f"{DOMAIN}_{entry_id}_{event_type.value}"


def get_tracker_ui_device_conflicts(
    tracker_ids: Sequence[str],
    ui_device_ids: Sequence[str],
    placeholder_ui_device_id: str | None,
) -> set[str]:
    """Find Velop devices selected as both trackers and UI devices.

    :param tracker_ids: Velop device IDs selected for presence tracking.
    :param ui_device_ids: Velop device IDs selected for additional UI entities.
    :param placeholder_ui_device_id: Placeholder UI-device ID, if configured.
    :returns: The overlapping Velop device IDs, excluding the placeholder device.
    """
    concrete_ui_device_ids = set(ui_device_ids)
    if placeholder_ui_device_id is not None:
        concrete_ui_device_ids.discard(placeholder_ui_device_id)

    return set(tracker_ids) & concrete_ui_device_ids


async def async_get_device_labels(mesh: Mesh) -> dict[str, str]:
    """Get the mesh devices and their adapter addresses for display.

    :param mesh: The mesh API instance.
    :returns: A mapping of Velop device IDs to display labels.
    """
    return get_device_labels(await mesh.async_get_devices())


def get_device_labels(devices: Sequence[DeviceEntity]) -> dict[str, str]:
    """Get display labels for mesh devices.

    :param devices: The mesh devices.
    :returns: A mapping of Velop device IDs to display labels.
    """
    labels: dict[str, str] = {}
    for device in devices:
        device_id = device.unique_id.value
        if device_id is None:
            continue

        labels[device_id] = device.name.value
        for adapter in device.adapter_info:
            labels[device_id] = f"{device.name.value} --> {adapter.mac}"

    return labels


def generate_unique_id(
    prefix: str | None,
    suffix: str | None,
    separator: str = "-",
) -> str:
    """Generate the unique ID for an entity using the given information.

    :param prefix: The prefix to use for the unique ID.
    :param suffix: The suffix to use for the unique ID.
    :param separator: The separator that should be used between unique_id parts.
    :returns: A string containing the unique ID.
    """

    if not prefix or not suffix:
        raise ValueError("Both prefix and suffix should be provided.")

    prefix_slug = slugify(prefix, separator=separator)
    suffix_slug = slugify(str(suffix), separator=separator)

    return f"{prefix_slug}{separator}{suffix_slug}"


def get_registry_device(
    hass: HomeAssistant, device_id: str, config_entry_id: str | None = None
) -> DeviceEntry | None:
    """Retrieve the device from the Home Assistant device registry.

    This is currently backwardly compatible with Home Assistant versions.

    :param hass: Home Assistant root object.
    :param device_id: ID of the device in the registry.
    :param: config_entry_id: Must be supplied if the Home Assistant version is higher then 2026.8.0.
    :returns: `DeviceEntry` object from the registry or `None` if not found.
    :raises ValueError: when supplied arguments are incorrect.
    """

    device_registry: DeviceRegistry = dr.async_get(hass)

    # TODO: fix up this branch when bumping min HA version
    if AwesomeVersion(HA_VERSION) >= AwesomeVersion("2026.8.0"):
        if config_entry_id is None:
            raise ValueError("config_entry_id must be supplied")

        found_device: DeviceEntry | None = (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, device_id),
                config_entry_id,
            )
        )
    else:
        found_device: DeviceEntry | None = device_registry.async_get_device(
            {(DOMAIN, device_id)}
        )

    return found_device


def remove_velop_device_from_registry(
    hass: HomeAssistant, device_id: str, config_entry_id: str | None = None
) -> None:
    """Remove a device from the registry."""

    device_registry: DeviceRegistry = dr.async_get(hass)
    found_device: DeviceEntry | None = get_registry_device(
        hass,
        device_id,
        config_entry_id,
    )
    found_device: DeviceEntry | None
    if found_device is not None:
        device_registry.async_remove_device(found_device.id)


def remove_velop_entities_from_registry(
    hass: HomeAssistant,
    config_entry_id: str,
    unique_ids: Iterable[str],
    platform: str | Platform,
) -> None:
    """Remove matching entities from the registry.

    :param hass: Home Assistant instance.
    :param config_entry_id: ID of the configuration entry that owns the entities.
    :param unique_ids: IDs of the entities to remove.
    :param platform: Platform the entities must belong to.
    """

    ids_to_remove = dict.fromkeys(unique_ids)
    if not ids_to_remove:
        return

    entity_registry: EntityRegistry = er.async_get(hass)
    config_entities: list[RegistryEntry] = er.async_entries_for_config_entry(
        entity_registry, config_entry_id
    )
    entities_by_unique_id: dict[str, RegistryEntry] = {}
    for entity in config_entities:
        entities_by_unique_id.setdefault(entity.unique_id, entity)

    for unique_id in ids_to_remove:
        entity = entities_by_unique_id.get(unique_id)
        if entity is None:
            continue

        if entity.domain != str(platform):
            _LOGGER.debug(
                "entity found but platforms do not match, requested: %s, found: %s, skipping",
                platform,
                entity.domain,
            )
            continue

        _LOGGER.debug("removing %s", entity.entity_id)
        entity_registry.async_remove(entity.entity_id)


async def async_get_integration_version(hass: HomeAssistant) -> AwesomeVersion | None:
    """Retrieve the version number for the integration."""

    ret: Integration = await async_get_integration(hass, DOMAIN)
    return ret.version
