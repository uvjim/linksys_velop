"""The Linksys Velop integration."""

# region #-- imports --#
import logging
import uuid
from typing import Any

from awesomeversion import AwesomeVersion
from homeassistant.const import CONF_PASSWORD, Platform
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType
from pyvelop.mesh import Mesh

from .const import (
    CONF_API_REQUEST_TIMEOUT,
    CONF_DEVICE_TRACKERS,
    CONF_DEVICE_TRACKERS_TO_REMOVE,
    CONF_NODE,
    CONF_REDACT_OPTIONS,
    CONF_SELECT_TEMP_UI_DEVICE,
    CONF_UI_DEVICES_TO_REMOVE,
    CONF_UI_PLACEHOLDER_DEVICE_ID,
    DEF_API_REQUEST_TIMEOUT,
    DOMAIN,
    MIN_HA_VERSION,
)
from .coordinator import (
    LinksysVelopConfigEntry,
    LinksysVelopDeviceTrackerDataUpdateCoordinator,
    LinksysVelopGeneralDataUpdateCoordinator,
    LinksysVelopRuntimeData,
    get_mesh_device_for_config_entry,
    handle_missing_trackers,
)
from .helpers import (
    async_get_integration_version,
    generate_unique_id,
    remove_velop_device_from_registry,
    remove_velop_entities_from_registry,
)
from .logger import Logger
from .repairs import create_or_clear_tracker_ui_device_conflict_issues
from .services import async_setup_services

# endregion

_LOGGER: Logger = Logger(logging.getLogger(__name__))
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_PLATFORMS: tuple[Platform, ...] = (
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.UPDATE,
)


def _convert_entity_unique_id(entity: er.RegistryEntry) -> dict[str, Any]:
    """Determine the new unique ID for the given entity."""

    old_sep: str = "::"
    if old_sep in entity.unique_id:
        old_id_parts: list[str] = entity.unique_id.split(old_sep)
        if len(old_id_parts) > 1:
            new_unique_id: str = generate_unique_id(old_id_parts[0], old_id_parts[-1])
            return {"new_unique_id": new_unique_id}

    return {}


def _convert_mlo_entity_unique_id(
    entity: er.RegistryEntry,
) -> dict[str, Any]:
    """Correct the Multi-Link Operation binary sensor unique ID.

    :param entity: The entity registry entry to convert.
    :returns: A mapping containing the corrected unique ID, or an empty mapping.
    """

    old_suffix = "-muti-link-operation-mlo"
    new_suffix = "-multi-link-operation-mlo"

    if entity.domain == Platform.BINARY_SENSOR and entity.unique_id.endswith(
        old_suffix
    ):
        return {"new_unique_id": entity.unique_id[: -len(old_suffix)] + new_suffix}

    return {}


def _create_device_tracker_coordinator(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry, api: Mesh
) -> LinksysVelopDeviceTrackerDataUpdateCoordinator:
    """Create the device tracker DataUpdateCoordinator.

    :param hass: The Home Assistant core instance.
    :param entry: The config entry containing polling intervals.
    :param api: The Mesh API instance to be used by the coordinator.
    :returns: A configured LinksysVelopDeviceTrackerDataUpdateCoordinator instance.
    """

    return LinksysVelopDeviceTrackerDataUpdateCoordinator(
        hass,
        _LOGGER.get_logger(),
        config_entry=config_entry,
        api=api,
        name=f"{DOMAIN} device tracker ({config_entry.title})",
    )


def _create_general_coordinator(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry, api: Mesh
) -> LinksysVelopGeneralDataUpdateCoordinator:
    """Create the general DataUpdateCoordinator.

    :param hass: The Home Assistant core instance.
    :param entry: The config entry containing polling intervals.
    :param api: The Mesh API instance to be used by the coordinator.
    :returns: A configured LinksysVelopGeneralDataUpdateCoordinator instance.
    """

    return LinksysVelopGeneralDataUpdateCoordinator(
        hass,
        _LOGGER.get_logger(),
        config_entry=config_entry,
        api=api,
        name=f"{DOMAIN} general ({config_entry.title})",
    )


def _create_mesh_api(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry
) -> Mesh:
    """Create the Mesh API instance.

    :param hass: The Home Assistant core instance.
    :param config_entry: The config entry containing API credentials and options.
    :returns: An initialized Mesh API instance.
    """
    return Mesh(
        node=config_entry.options[CONF_NODE],
        password=config_entry.options[CONF_PASSWORD],
        request_timeout=config_entry.options.get(
            CONF_API_REQUEST_TIMEOUT, DEF_API_REQUEST_TIMEOUT
        ),
        session=async_get_clientsession(hass=hass),
        supplementary_redactions=config_entry.options.get(CONF_REDACT_OPTIONS),
    )


async def async_cleanup_device_registry(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry
) -> dict[str, Any]:
    """Handle removal of unwanted devices and trackers from the registry.

    :param hass: The Home Assistant core instance.
    :param config_entry: The config entry containing the list of devices/trackers to remove.
    :returns: A updated data dictionary with cleanup lists cleared.
    """
    new_data = {**config_entry.data}

    # remove device trackers
    connections = set()
    mesh_device = get_mesh_device_for_config_entry(hass, config_entry)
    if mesh_device:
        connections = set(mesh_device.connections)

    trackers_to_remove = new_data.get(CONF_DEVICE_TRACKERS_TO_REMOVE, [])
    remove_velop_entities_from_registry(
        hass,
        config_entry.entry_id,
        (
            generate_unique_id(config_entry.entry_id, tracker)
            for tracker in trackers_to_remove
        ),
        Platform.DEVICE_TRACKER,
    )

    for tracker in trackers_to_remove:
        # update local connection set based on coordinator data
        mesh_data = config_entry.runtime_data.coordinator_general.data
        if mesh_data:
            device = next(
                (d for d in mesh_data.devices if d.unique_id.value == tracker), None
            )
            if device:
                adi = next(iter(device.adapter_info), None)
                if adi:
                    connections.discard(
                        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(adi.mac))
                    )

    # update mesh device in registry
    if mesh_device:
        dr.async_get(hass).async_update_device(
            mesh_device.id, new_connections=connections
        )

    # remove UI devices after updating the mesh connections. A UI device may
    # already have been merged into the Mesh registry entry by a MAC collision.
    for ui_device in new_data.get(CONF_UI_DEVICES_TO_REMOVE, []):
        remove_velop_device_from_registry(hass, ui_device, config_entry.entry_id)
    new_data[CONF_UI_DEVICES_TO_REMOVE] = []

    new_data[CONF_DEVICE_TRACKERS_TO_REMOVE] = []
    return new_data


async def async_migrate_entry(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
) -> bool:
    """Migrate entries.

    :param hass: The Home Assistant core instance.
    :param config_entry: The config entry containing the list of devices/trackers to remove.
    :returns: `True` if successful, `False` otherwise.
    """

    _LOGGER.debug(
        "migrating configuration from version %s.%s",
        config_entry.version,
        config_entry.minor_version,
    )

    new_data: dict[str, Any] = {**config_entry.data}
    new_options: dict[str, Any] = {**config_entry.options}
    ret: bool = False

    if config_entry.version == 1:
        # migrate the ui device id
        ## v1 only set this in the ui_devices, however, this causes issues with multiple instances.
        ## if the placeholder device is already in use, ensure it exists in the data so the ConfigEntry
        ## can pick it up.
        ## The placeholder device was an all 0 guid - this will be randomised from v2 onwards.

        # placeholder device is enabled and it isn't set in data
        if (
            config_entry.options.get(CONF_SELECT_TEMP_UI_DEVICE, False)
            and new_data.get(CONF_UI_PLACEHOLDER_DEVICE_ID) is None
        ):
            new_data[CONF_UI_PLACEHOLDER_DEVICE_ID] = str(uuid.UUID(int=0))

        # migrate the ui devices/trackers that should be removed
        new_data[CONF_DEVICE_TRACKERS_TO_REMOVE] = new_options.pop(
            CONF_DEVICE_TRACKERS_TO_REMOVE, []
        )
        new_data[CONF_UI_DEVICES_TO_REMOVE] = new_options.pop(
            CONF_UI_DEVICES_TO_REMOVE, []
        )

        # remove old options
        new_options.pop("logging_jnap_response", None)
        new_options.pop("logging_serial", None)
        new_options.pop("logging_mode", None)
        new_options.pop("logging_options", None)
        new_options.pop("ui_devices_missing", None)
        new_options.pop("tracked_missing", None)

        # update config_entry version
        ret = hass.config_entries.async_update_entry(
            config_entry,
            data=new_data,
            options=new_options,
            version=2,
        )

    if config_entry.version == 2:
        # migrate the unique_id property for all entities
        await er.async_migrate_entries(
            hass, config_entry.entry_id, _convert_entity_unique_id
        )

        ret = hass.config_entries.async_update_entry(
            config_entry,
            data=new_data,
            options=new_options,
            version=3,
        )

    if config_entry.version == 3:
        await er.async_migrate_entries(
            hass,
            config_entry.entry_id,
            _convert_mlo_entity_unique_id,
        )

        ret = hass.config_entries.async_update_entry(
            config_entry,
            data=new_data,
            options=new_options,
            version=4,
            minor_version=0,
        )

    _LOGGER.debug(
        "migration to configuration version %s.%s successful",
        config_entry.version,
        config_entry.minor_version,
    )
    return ret


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration.

    :param hass: The Home Assistant core instance.
    :param config: Configuration dictionary provided by Home Assistant.
    :returns: `True` when successful, `False` otherwise.
    """

    # version check
    if AwesomeVersion(HA_VERSION) < AwesomeVersion(MIN_HA_VERSION):
        msg = (
            "This integration requires at least Home Assistant version "
            f"{MIN_HA_VERSION}, you are running version {HA_VERSION}. "
            "Please upgrade Home Assistant to continue using this integration."
        )
        _LOGGER.critical(msg)
        return False

    # service definition
    async_setup_services(hass)

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry
) -> bool:
    """Create a config entry.

    :param hass: The Home Assistant core instance.
    :param config_entry: The config entry for this specific instance of the integration.
    :returns: True if setup was successful, False otherwise.
    """

    _LOGGER.debug(
        "using integration version: %s", await async_get_integration_version(hass)
    )

    # initialize API and Coordinator
    mesh_api = _create_mesh_api(hass, config_entry)
    coordinator_general = _create_general_coordinator(hass, config_entry, mesh_api)
    coordinator_device_tracker = (
        _create_device_tracker_coordinator(hass, config_entry, mesh_api)
        if config_entry.options.get(CONF_DEVICE_TRACKERS)
        else None
    )

    # initialize runtime data
    config_entry.runtime_data = LinksysVelopRuntimeData(
        api=mesh_api,
        coordinator_general=coordinator_general,
        coordinator_device_tracker=coordinator_device_tracker,
    )
    await coordinator_general.async_config_entry_first_refresh()
    if coordinator_device_tracker is not None:
        if (mesh_data := coordinator_general.data) is not None:
            available_ids = {
                device_id
                for device in mesh_data.devices
                if (device_id := device.unique_id.value) is not None
            }
            missing_ids = tuple(
                tracker_id
                for tracker_id in config_entry.options.get(CONF_DEVICE_TRACKERS, [])
                if tracker_id not in available_ids
            )
            if missing_ids:
                handle_missing_trackers(hass, config_entry, missing_ids)
        await coordinator_device_tracker.async_config_entry_first_refresh()

    create_or_clear_tracker_ui_device_conflict_issues(hass, config_entry)

    # Apply pending removals before entities are registered. In particular,
    # clear tracker MAC connections before a resolved UI device is set up.
    updated_data = await async_cleanup_device_registry(hass, config_entry)
    hass.config_entries.async_update_entry(config_entry, data=updated_data)

    # setup platforms
    _LOGGER.debug("setting up platforms: %s", list(map(str, _PLATFORMS)))
    await hass.config_entries.async_forward_entry_setups(config_entry, _PLATFORMS)

    return True


async def async_unload_entry(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry
) -> bool:
    """Cleanup when unloading a config entry.

    :param hass: The Home Assistant core instance.
    :param config_entry: The config entry for this specific instance of the integration.
    :returns: True if setup was successful, False otherwise.
    """

    # clean up the platforms
    _LOGGER.debug("cleaning up platforms: %s", _PLATFORMS)
    ret = await hass.config_entries.async_unload_platforms(config_entry, _PLATFORMS)

    return ret
