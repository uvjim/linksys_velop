"""Shared setup helpers for Linksys Velop entity platforms."""

from collections.abc import Callable

from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import (
    CoordinatorTimers,
    LinksysVelopConfigEntry,
    LinksysVelopDataUpdateCoordinatorMultiUse,
)


def setup_entity_platform(
    config_entry: LinksysVelopConfigEntry,
    async_add_entities: AddEntitiesCallback,
    *,
    remove_stale_entities: Callable[
        [LinksysVelopDataUpdateCoordinatorMultiUse], None
    ],
    create_static_entities: Callable[
        [LinksysVelopDataUpdateCoordinatorMultiUse, AddEntitiesCallback], None
    ],
    create_node_entities: Callable[[], None] | None = None,
) -> None:
    """Set up entities for a Linksys Velop platform.

    :param config_entry: The configuration entry being set up.
    :param async_add_entities: Home Assistant's entity creation callback.
    :param remove_stale_entities: Remove entities no longer supported.
    :param create_static_entities: Create the platform's initial entities.
    :param create_node_entities: Optionally create entities for new nodes and
        subscribe to mesh updates.
    """
    coordinator = config_entry.runtime_data.coordinator

    remove_stale_entities(coordinator)
    create_static_entities(coordinator, async_add_entities)

    if create_node_entities is None:
        return

    create_node_entities()
    config_entry.async_on_unload(
        coordinator.add_listener_for_timer_type(
            CoordinatorTimers.MESH,
            create_node_entities,
        )
    )
