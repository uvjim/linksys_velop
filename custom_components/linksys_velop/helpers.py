"""Helpers."""

# region #-- imports --#
import logging
import os
import stat
from collections.abc import Iterable, Sequence
from pathlib import Path

from awesomeversion import AwesomeVersion
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntry, DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry, RegistryEntry
from homeassistant.loader import Integration, async_get_integration
from homeassistant.util import slugify
from pyvelop.mesh import Mesh
from pyvelop.mesh_entity import DeviceEntity

from .const import DOMAIN, EventSubTypes, ImageDirectoryErrorReason
from .exceptions import ImageDirectoryError
from .logger import Logger

# endregion


_LOGGER: Logger = Logger(logging.getLogger(__name__))


def resolve_image_directory(hass: HomeAssistant, configured_path: str) -> Path | None:
    """Translate a configured image directory into a filesystem path.

    :param hass: Home Assistant instance.
    :param configured_path: The configured filesystem path or legacy /local path.
    :returns: The directory path, or None if no path is set.
    """
    configured_path = configured_path.strip()
    if not configured_path:
        return None
    if configured_path == "/local" or configured_path.startswith("/local/"):
        return Path(hass.config.path("www")) / (
            configured_path.removeprefix("/local").lstrip("/")
        )
    directory = Path(configured_path)
    if not directory.is_absolute():
        return Path(hass.config.path(configured_path))
    return directory


def validate_image_directory(hass: HomeAssistant, configured_path: str) -> Path | None:
    """Resolve and validate an image directory; perform filesystem checks off-loop.

    :param hass: Home Assistant instance.
    :param configured_path: The configured filesystem path or legacy /local path.
    :returns: The resolved directory, or None if no path is set.
    :raises ImageDirectoryError: If the directory is invalid or inaccessible.
    """
    directory = resolve_image_directory(hass, configured_path)
    if directory is None:
        return None

    try:
        resolved = directory.resolve()
        path = configured_path.strip()
        is_config_relative = (
            not Path(path).is_absolute()
            or path == "/local"
            or path.startswith("/local/")
        )
        if is_config_relative and not resolved.is_relative_to(
            Path(hass.config.path()).resolve()
        ):
            raise ImageDirectoryError(
                ImageDirectoryErrorReason.OUTSIDE_CONFIG, configured_path
            )
        if not stat.S_ISDIR(resolved.stat().st_mode):
            raise ImageDirectoryError(
                ImageDirectoryErrorReason.NOT_DIRECTORY, configured_path
            )
        if not os.access(resolved, os.R_OK | os.X_OK):
            raise ImageDirectoryError(
                ImageDirectoryErrorReason.NOT_ACCESSIBLE, configured_path
            )
    except FileNotFoundError as err:
        raise ImageDirectoryError(
            ImageDirectoryErrorReason.NOT_FOUND, configured_path
        ) from err
    except NotADirectoryError as err:
        raise ImageDirectoryError(
            ImageDirectoryErrorReason.NOT_DIRECTORY, configured_path
        ) from err
    except PermissionError as err:
        raise ImageDirectoryError(
            ImageDirectoryErrorReason.NOT_ACCESSIBLE, configured_path
        ) from err
    except (OSError, ValueError) as err:
        raise ImageDirectoryError(
            ImageDirectoryErrorReason.INVALID, configured_path, str(err)
        ) from err
    return resolved


def get_event_signal(entry_id: str, event_type: EventSubTypes) -> str:
    """Get the signal name for an event on a particular mesh.

    :param entry_id: The mesh configuration entry ID.
    :param event_type: The type of event.
    :returns: The signal name.
    """
    return f"{DOMAIN}_{entry_id}_{event_type.value}"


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
    hass: HomeAssistant, device_id: str, config_entry_id: str
) -> DeviceEntry | None:
    """Retrieve the device from the Home Assistant device registry.

    :param hass: Home Assistant root object.
    :param device_id: ID of the device in the registry.
    :param config_entry_id: ID of the config entry owning the device.
    :returns: `DeviceEntry` object from the registry or `None` if not found.
    """

    device_registry: DeviceRegistry = dr.async_get(hass)
    return device_registry.async_get_device_by_identifier(
        (DOMAIN, device_id),
        config_entry_id,
    )


def get_mesh_device_for_config_entry[T](
    hass: HomeAssistant, config_entry: ConfigEntry[T]
) -> DeviceEntry | None:
    """Retrieve the Mesh device from the registry.

    :param hass: Home Assistant root object.
    :param config_entry: Config entry to look-up the mesh for.
    :returns: `DeviceEntry` from the Home Assistant registry if one exists. `None` otherwise.
    """

    return get_registry_device(hass, config_entry.entry_id, config_entry.entry_id)


def remove_velop_device_from_registry(
    hass: HomeAssistant, device_id: str, config_entry_id: str
) -> None:
    """Remove a device from the registry."""

    device_registry: DeviceRegistry = dr.async_get(hass)
    found_device: DeviceEntry | None = get_registry_device(
        hass,
        device_id,
        config_entry_id,
    )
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
