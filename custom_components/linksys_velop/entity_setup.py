"""Shared setup helpers for Linksys Velop entity platforms."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import (
    CoordinatorTimers,
    LinksysVelopConfigEntry,
    LinksysVelopDataUpdateCoordinatorMultiUse,
)
from .entities import (
    EntityPlan,
    LinksysVelopEntityDescription,
    combine_entity_plans,
)
from .helpers import generate_unique_id, remove_velop_entity_from_registry


@dataclass(frozen=True, kw_only=True)
class PlannedEntityPlatform[DescriptionT: LinksysVelopEntityDescription]:
    """Provide the planning and creation functions for a platform."""

    platform: str
    plan_static_entities: Callable[
        [LinksysVelopDataUpdateCoordinatorMultiUse], EntityPlan[DescriptionT]
    ]
    create_entities: Callable[
        [LinksysVelopDataUpdateCoordinatorMultiUse, EntityPlan[DescriptionT]],
        Sequence[Entity],
    ]
    plan_node_entities: (
        Callable[
            [LinksysVelopDataUpdateCoordinatorMultiUse, set[str]],
            EntityPlan[DescriptionT],
        ]
        | None
    ) = None


def setup_entity_platform[DescriptionT: LinksysVelopEntityDescription](
    config_entry: LinksysVelopConfigEntry,
    async_add_entities: AddEntitiesCallback,
    *,
    planned: PlannedEntityPlatform[DescriptionT],
) -> None:
    """Set up a platform using entity plans.

    :param config_entry: The configuration entry being set up.
    :param async_add_entities: Home Assistant's entity creation callback.
    :param planned: The planning and creation functions for a plan-based platform.
    """
    coordinator = config_entry.runtime_data.coordinator
    known_nodes: set[str] = set()

    # find the mesh units that have an id, if mesh data is available
    def current_node_ids() -> set[str]:
        mesh = coordinator.data.mesh
        if mesh is None:
            return set()
        return {
            node.unique_id.value
            for node in mesh.nodes
            if node.unique_id.value is not None
        }

    # work out what to create or remove for the mesh, devices and current nodes
    static_plan = planned.plan_static_entities(coordinator)
    node_planner = planned.plan_node_entities
    node_ids = current_node_ids() if node_planner is not None else set()
    node_plan = (
        node_planner(coordinator, node_ids) if node_planner is not None else None
    )
    initial_plan = combine_entity_plans(
        *([static_plan, node_plan] if node_plan is not None else [static_plan]),
        platform=planned.platform,
    )
    # keep anything that is due to be created, even if another plan says to remove it
    expected_ids = {
        generate_unique_id(target_id, description.name)
        for target_id, description in initial_plan.create
    }
    for unique_id in initial_plan.remove - expected_ids:
        remove_velop_entity_from_registry(
            coordinator.hass, config_entry.entry_id, unique_id, planned.platform
        )

    # add entities that are not tied to individual nodes
    static_entities = planned.create_entities(coordinator, static_plan)
    if static_entities:
        async_add_entities(static_entities)

    if node_planner is None or node_plan is None:
        return

    # remember every current node, even if it has no entities to add
    node_entities = planned.create_entities(coordinator, node_plan)
    known_nodes.update(node_ids)
    if node_entities:
        async_add_entities(node_entities)

    def create_new_nodes() -> None:
        # only add entities for nodes that have not been seen before
        new_nodes = current_node_ids() - known_nodes
        if not new_nodes:
            return

        plan = combine_entity_plans(
            node_planner(coordinator, new_nodes), platform=planned.platform
        )
        entities = planned.create_entities(coordinator, plan)
        known_nodes.update(new_nodes)
        if entities:
            async_add_entities(entities)

    # check for new nodes on mesh updates and stop listening when the entry unloads
    config_entry.async_on_unload(
        coordinator.add_listener_for_timer_type(
            CoordinatorTimers.MESH, create_new_nodes
        )
    )
