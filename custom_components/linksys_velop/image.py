"""Image entities for Linksys Velop."""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import override

from homeassistant.components.image import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.image import ImageEntity, ImageEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from pyvelop.mesh_entity import DeviceEntity, NodeEntity

from .const import CONF_NODE_IMAGES, CONF_UI_DEVICES, DEF_SCAN_INTERVAL
from .coordinator import (
    LinksysVelopConfigEntry,
    LinksysVelopGeneralDataUpdateCoordinator,
)
from .entities import (
    EntityPlan,
    EntityType,
    LinksysVelopEntityDescription,
    LinksysVelopGeneralCoordinatorEntity,
    build_entity_plan,
    combine_entity_plans,
)
from .entity_setup import PlannedEntityPlatform, setup_entity_platform
from .exceptions import ImageDirectoryError
from .helpers import validate_image_directory
from .repairs import update_image_directory_issue

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class LinksysVelopImageEntityDescription(
    LinksysVelopEntityDescription, ImageEntityDescription
):
    """Describe a Linksys Velop image."""

    name: str = field()


ENTITIES: Mapping[str, tuple[LinksysVelopImageEntityDescription, ...]] = (
    MappingProxyType(
        {
            "image": (
                LinksysVelopImageEntityDescription(
                    key="image",
                    name="Image",
                    target_type=EntityType.DEVICE,
                    translation_key="image",
                ),
                LinksysVelopImageEntityDescription(
                    key="image",
                    name="Image",
                    target_type=EntityType.NODE,
                    translation_key="image",
                ),
            ),
        }
    )
)


def _image_path(directory: Path, image_name: str) -> Path:
    """Find an image inside the chosen folder.

    :param directory: Folder containing the images.
    :param image_name: Image name without the `.png` ending.
    :returns: The full path to the image.
    :raises ValueError: If the name or path leads outside the folder.
    """
    if image_name in (".", "..") or "/" in image_name or "\\" in image_name:
        raise ValueError(f"Invalid Linksys image name: {image_name!r}")

    root = directory.resolve()
    image_path = (root / f"{image_name}.png").resolve()
    if not image_path.is_relative_to(root):
        raise ValueError(
            f"Linksys image path escapes the configured directory: {image_path}"
        )
    return image_path


def _image_metadata(
    hass: HomeAssistant, configured_path: str, image_name: str
) -> tuple[int, int] | None:
    """Find when an image was last changed and how large it is.

    :param hass: Home Assistant instance.
    :param configured_path: Configured folder containing the images.
    :param image_name: Image name without the `.png` ending.
    :returns: The last change time in nanoseconds and size in bytes,
        or None if no folder is configured.
    """
    directory = validate_image_directory(hass, configured_path)
    if directory is None:
        return None
    stat = _image_path(directory, image_name).stat()
    return stat.st_mtime_ns, stat.st_size


def _read_image(
    hass: HomeAssistant, configured_path: str, image_name: str
) -> bytes | None:
    """Read an image from the chosen folder.

    :param hass: Home Assistant instance.
    :param configured_path: Configured folder containing the images.
    :param image_name: Image name without the `.png` ending.
    :returns: The image as bytes, or None if it cannot be read.
    """
    try:
        directory = validate_image_directory(hass, configured_path)
        if directory is None:
            return None
        return _image_path(directory, image_name).read_bytes()
    except ImageDirectoryError as err:
        _LOGGER.warning("Unable to read Linksys image: %s", err)
    except ValueError as err:
        _LOGGER.warning("%s", err)
    except OSError as err:
        _LOGGER.warning(
            "Unable to read Linksys image %r in %s: %s",
            image_name,
            configured_path,
            err,
        )
    return None


class LinksysVelopImageEntity(LinksysVelopGeneralCoordinatorEntity, ImageEntity):
    """Represent a node or device image."""

    entity_description: LinksysVelopImageEntityDescription
    _entity_domain = ENTITY_DOMAIN
    _attr_content_type = "image/png"

    def __init__(
        self,
        *,
        coordinator: LinksysVelopGeneralDataUpdateCoordinator,
        description: LinksysVelopImageEntityDescription,
        target_id: str,
    ) -> None:
        """Set up an image for a node or device.

        :param coordinator: The coordinator that keeps the mesh information up to date.
        :param description: Details describing the image entity.
        :param target_id: The ID of the node, device or Device Browser.
        """
        super().__init__(
            coordinator=coordinator, description=description, target_id=target_id
        )
        ImageEntity.__init__(self, coordinator.hass)
        self._last_image_source = self._image_source()
        self._metadata_source = self._last_image_source
        self._last_file_metadata: tuple[int, int] | None = None
        self._last_file_error: str | None = None
        self._file_check_task: asyncio.Task[None] | None = None
        self._attr_image_last_updated = dt_util.utcnow()

    def _image_source(self) -> tuple[str | None, str | None] | None:
        """Find the device and image currently being shown.

        :returns: The device ID and image name, either of which may be None,
            or None if no node or device is available.
        """
        target = self._get_target()
        if isinstance(target, NodeEntity):
            image_name = target.model.value
        elif isinstance(target, DeviceEntity):
            image_name = target.ui_type.value
        else:
            return None

        return target.unique_id.value, str(image_name) if image_name else None

    async def _async_file_metadata(
        self, image_source: tuple[str | None, str | None] | None
    ) -> tuple[int, int] | None:
        """Check when an image file was last changed and how large it is.

        :param image_source: The device ID and image name, or None if unavailable.
        :returns: The last change time in nanoseconds and size in bytes,
            or None if the image is unavailable or cannot be checked.
        """
        configured_path = self.coordinator.config_entry.options.get(
            CONF_NODE_IMAGES, ""
        )
        if image_source is None or not image_source[1] or not configured_path.strip():
            self._last_file_error = None
            return None

        try:
            metadata = await self.hass.async_add_executor_job(
                _image_metadata, self.hass, configured_path, image_source[1]
            )
        except (ImageDirectoryError, OSError, ValueError) as err:
            error = f"{type(err).__name__}: {err}"
            if error != self._last_file_error:
                _LOGGER.warning("Unable to check Linksys image metadata: %s", error)
            self._last_file_error = error
            return None

        self._last_file_error = None
        return metadata

    @override
    async def async_added_to_hass(self) -> None:
        """Record the current file details before listening for mesh updates."""
        source = self._image_source()
        self._last_file_metadata = await self._async_file_metadata(source)
        self._metadata_source = source
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel_file_check)

        current_source = self._image_source()
        if current_source != self._last_image_source:
            self._last_image_source = current_source
            self.async_update_token()
            self._attr_image_last_updated = dt_util.utcnow()
        if current_source != source:
            self._schedule_file_check(current_source)

    @callback
    def _cancel_file_check(self) -> None:
        """Cancel a file check that is still running."""
        if self._file_check_task is not None:
            self._file_check_task.cancel()
            self._file_check_task = None

    @callback
    def _schedule_file_check(
        self, image_source: tuple[str | None, str | None] | None
    ) -> None:
        """Start a file check, cancelling any earlier check still running.

        :param image_source: The device ID and image name, or None if unavailable.
        """
        self._cancel_file_check()
        self._file_check_task = self.hass.async_create_task(
            self._async_check_image_file(image_source)
        )

    async def _async_check_image_file(
        self, image_source: tuple[str | None, str | None] | None
    ) -> None:
        """Refresh the image if its file has changed.

        :param image_source: The device ID and image name, or None if unavailable.
        """
        metadata = await self._async_file_metadata(image_source)
        if image_source != self._image_source():
            return
        if (
            image_source == self._metadata_source
            and metadata != self._last_file_metadata
        ):
            self.async_update_token()
            self._attr_image_last_updated = dt_util.utcnow()
            self.async_write_ha_state()
        self._metadata_source = image_source
        self._last_file_metadata = metadata

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Refresh the image if its source changes and check the file."""
        image_source = self._image_source()
        if image_source != self._last_image_source:
            self._last_image_source = image_source
            self.async_update_token()
            self._attr_image_last_updated = dt_util.utcnow()
        super()._handle_coordinator_update()
        self._schedule_file_check(image_source)

    @override
    async def async_image(self) -> bytes | None:
        """Read the image for the selected node model or device icon.

        :returns: The image as bytes, or None if it is unavailable.
        """
        image_source = self._image_source()
        if image_source is None or not (image_name := image_source[1]):
            return None

        configured_path = self.coordinator.config_entry.options.get(
            CONF_NODE_IMAGES, ""
        )
        if not configured_path.strip():
            return None

        return await self.hass.async_add_executor_job(
            _read_image, self.hass, configured_path, image_name
        )


def _plan_static_entities(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
) -> EntityPlan[LinksysVelopImageEntityDescription]:
    """Choose images to create for the devices shown in Home Assistant.

    :param coordinator: The coordinator holding the mesh settings.
    :returns: A plan containing the device images to create.
    """
    if not coordinator.config_entry.options.get(CONF_NODE_IMAGES, "").strip():
        return EntityPlan(platform=ENTITY_DOMAIN)

    plans = (
        build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=device_id,
            scope=EntityType.DEVICE,
            descriptions=ENTITIES,
            is_supported=lambda _: True,
            can_create=lambda _: True,
        )
        for device_id in coordinator.config_entry.options.get(CONF_UI_DEVICES, [])
    )
    return combine_entity_plans(*plans, platform=ENTITY_DOMAIN)


def _plan_node_entities(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator, node_ids: set[str]
) -> EntityPlan[LinksysVelopImageEntityDescription]:
    """Choose images to create for the nodes on the mesh.

    :param coordinator: The coordinator holding the mesh settings.
    :param node_ids: IDs of the nodes to create images for.
    :returns: A plan containing the node images to create.
    """
    if not coordinator.config_entry.options.get(CONF_NODE_IMAGES, "").strip():
        return EntityPlan(platform=ENTITY_DOMAIN)

    plans = (
        build_entity_plan(
            platform=ENTITY_DOMAIN,
            target_id=node_id,
            scope=EntityType.NODE,
            descriptions=ENTITIES,
            is_supported=lambda _: True,
            can_create=lambda _: True,
        )
        for node_id in node_ids
    )
    return combine_entity_plans(*plans, platform=ENTITY_DOMAIN)


def _create_planned_entities(
    coordinator: LinksysVelopGeneralDataUpdateCoordinator,
    plan: EntityPlan[LinksysVelopImageEntityDescription],
) -> tuple[LinksysVelopImageEntity, ...]:
    """Create the images listed in the plan.

    :param coordinator: The coordinator that keeps the mesh information up to date.
    :param plan: The images to create.
    :returns: The new image entities.
    """
    return tuple(
        LinksysVelopImageEntity(
            coordinator=coordinator, description=description, target_id=target_id
        )
        for target_id, description in plan.create
    )


async def _async_update_image_directory_issue(
    hass: HomeAssistant, config_entry: LinksysVelopConfigEntry
) -> None:
    """Check the image folder and update its repair.

    :param hass: The Home Assistant instance.
    :param config_entry: The settings for this mesh.
    """
    while True:
        configured_path = config_entry.options.get(CONF_NODE_IMAGES, "")
        error: ImageDirectoryError | None = None
        if configured_path.strip():
            try:
                await hass.async_add_executor_job(
                    validate_image_directory, hass, configured_path
                )
            except ImageDirectoryError as err:
                error = err
        if configured_path == config_entry.options.get(CONF_NODE_IMAGES, ""):
            update_image_directory_issue(hass, config_entry, error)
            return


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LinksysVelopConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up images for nodes and devices.

    :param hass: The Home Assistant instance.
    :param config_entry: The settings for this mesh.
    :param async_add_entities: The function used to add the image entities.
    """
    await _async_update_image_directory_issue(hass, config_entry)

    if config_entry.options.get(CONF_NODE_IMAGES, "").strip():
        check_task: asyncio.Task[None] | None = None

        @callback
        def schedule_directory_check(_: datetime) -> None:
            """Start a folder check, stopping any earlier check still running.

            :param _: The time supplied by Home Assistant.
            """
            nonlocal check_task
            if check_task is not None:
                check_task.cancel()
            check_task = hass.async_create_task(
                _async_update_image_directory_issue(hass, config_entry)
            )

        @callback
        def cancel_directory_check() -> None:
            """Stop a folder check that is still running."""
            if check_task is not None:
                check_task.cancel()

        interval = (
            config_entry.runtime_data.coordinator_general.update_interval
            or timedelta(seconds=DEF_SCAN_INTERVAL)
        )
        config_entry.async_on_unload(
            async_track_time_interval(hass, schedule_directory_check, interval)
        )
        config_entry.async_on_unload(cancel_directory_check)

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
