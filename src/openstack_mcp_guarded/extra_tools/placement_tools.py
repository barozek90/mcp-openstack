"""Placement tools: resource providers, inventories, usages and traits.

Everything here needs the admin role. Write tools are registered, but
hard-blocked by the default read-only policy.

Placement guards concurrent changes with the provider ``generation``: the
write tools read it right before the change, so a parallel update makes the
call fail with a conflict instead of being overwritten.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP
from openstack import exceptions
from openstack.placement.v1.resource_provider import ResourceProvider

from openstack_mcp_server.tools.base import get_openstack_conn

from .helpers import _ID_RE, DEFAULT_LIMIT, _pick, envelope

# First Placement microversion with traits / with parent providers.
_TRAITS_MICROVERSION = "1.6"
_PARENT_MICROVERSION = "1.14"

_INVENTORY_FIELDS = (
    "total", "reserved", "min_unit", "max_unit", "step_size",
    "allocation_ratio",
)


def _provider_view(provider: Any) -> dict[str, Any]:
    return _pick(
        provider,
        "id", "name", "generation", "parent_provider_id", "root_provider_id",
    )


def _inventory_view(inventory: Any) -> dict[str, Any]:
    return _pick(inventory, "resource_class", *_INVENTORY_FIELDS)


def _provider_id(conn: Any, provider: str) -> str:
    """Return the resource provider ID for a provider name or ID."""
    provider = provider.strip()
    if _ID_RE.match(provider):
        return provider
    return conn.placement.find_resource_provider(
        provider, ignore_missing=False
    ).id


class PlacementTools:
    """Resource providers, their inventories, usages, traits, aggregates."""

    def register_tools(self, mcp: FastMCP) -> None:
        # read
        mcp.tool()(self.get_resource_providers)
        mcp.tool()(self.get_resource_provider_detail)
        mcp.tool()(self.get_resource_provider_inventories)
        mcp.tool()(self.get_resource_provider_usages)
        mcp.tool()(self.get_resource_provider_traits)
        mcp.tool()(self.get_resource_provider_aggregates)
        mcp.tool()(self.get_traits)
        # write (blocked by default policy)
        mcp.tool()(self.create_resource_provider)
        mcp.tool()(self.update_resource_provider)
        mcp.tool()(self.delete_resource_provider)
        mcp.tool()(self.set_resource_provider_inventory)
        mcp.tool()(self.delete_resource_provider_inventory)
        mcp.tool()(self.set_resource_provider_traits)
        mcp.tool()(self.set_resource_provider_aggregates)
        mcp.tool()(self.create_trait)
        mcp.tool()(self.delete_trait)

    # ------------------------------------------------------------------
    # read
    # ------------------------------------------------------------------

    def get_resource_providers(
        self,
        name: str | None = None,
        in_tree: str | None = None,
        member_of: str | None = None,
        required: str | None = None,
        resources: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict:
        """List Placement resource providers (admin only, limit=0: no limit).

        ``name`` matches exactly. ``in_tree`` (provider ID) keeps one provider
        tree, ``member_of`` (placement aggregate ID) one aggregate.
        ``required`` filters by traits, e.g. ``HW_CPU_X86_AVX2,!CUSTOM_X``.
        ``resources`` keeps providers with free capacity, e.g.
        ``VCPU:4,MEMORY_MB:8192``.
        """
        conn = get_openstack_conn()
        filters = {
            "name": name,
            "in_tree": in_tree,
            "member_of": member_of,
            "required": required,
            "resources": resources,
        }
        query = {key: value for key, value in filters.items() if value}
        return envelope(
            (
                _provider_view(p)
                for p in conn.placement.resource_providers(**query)
            ),
            limit,
        )

    def get_resource_provider_detail(self, provider: str) -> dict:
        """Get one resource provider by name or ID (admin only)."""
        conn = get_openstack_conn()
        return _provider_view(
            conn.placement.get_resource_provider(_provider_id(conn, provider))
        )

    def get_resource_provider_inventories(self, provider: str) -> dict:
        """List inventories (capacity per resource class) of a provider.

        ``provider`` is a name or ID. Schedulable capacity of a class is
        ``(total - reserved) * allocation_ratio``.
        """
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        return {
            "resource_provider_id": provider_id,
            "inventories": [
                _inventory_view(i)
                for i in conn.placement.resource_provider_inventories(
                    provider_id
                )
            ],
        }

    def get_resource_provider_usages(self, provider: str) -> dict:
        """Get used amounts per resource class of a provider (name or ID)."""
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        result = conn.placement.fetch_resource_provider_usages(provider_id)
        return {"resource_provider_id": provider_id, "usages": result.usages}

    def get_resource_provider_traits(self, provider: str) -> dict:
        """List traits of a resource provider (name or ID)."""
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        result = conn.placement.get_resource_provider_trait(provider_id)
        return {
            "resource_provider_id": provider_id,
            "generation": result.resource_provider_generation,
            "traits": result.traits,
        }

    def get_resource_provider_aggregates(self, provider: str) -> dict:
        """List placement aggregate IDs of a resource provider (name or ID)."""
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        result = conn.placement.fetch_resource_provider_aggregates(provider_id)
        return {
            "resource_provider_id": provider_id,
            "aggregates": result.aggregates,
        }

    def get_traits(
        self,
        name: str | None = None,
        prefix: str | None = None,
        associated: bool | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict:
        """List Placement trait names (admin only, limit=0: no limit).

        ``name`` matches one trait exactly, ``prefix`` e.g. ``CUSTOM_``.
        ``associated=True`` keeps traits set on at least one provider,
        ``False`` the unused ones.
        """
        conn = get_openstack_conn()
        params: dict[str, str] = {}
        if name:
            params["name"] = f"in:{name}"
        elif prefix:
            params["name"] = f"startswith:{prefix}"
        if associated is not None:
            params["associated"] = "true" if associated else "false"
        # Raw listing: ``conn.placement.traits()`` drops the query parameters.
        response = conn.placement.get(
            "/traits", params=params, microversion=_TRAITS_MICROVERSION
        )
        exceptions.raise_from_response(response)
        return envelope(
            (
                trait
                for trait in response.json()["traits"]
                # name and prefix share one server-side parameter
                if not prefix or trait.startswith(prefix)
            ),
            limit,
        )

    # ------------------------------------------------------------------
    # write: resource providers
    # ------------------------------------------------------------------

    def create_resource_provider(
        self,
        name: str,
        provider_id: str | None = None,
        parent_provider_id: str | None = None,
    ) -> dict:
        """Create a resource provider (optionally as a child of another one)."""
        conn = get_openstack_conn()
        attrs: dict[str, Any] = {"name": name}
        if provider_id:
            attrs["id"] = provider_id
        if parent_provider_id:
            attrs["parent_provider_id"] = parent_provider_id
        return _provider_view(conn.placement.create_resource_provider(**attrs))

    def update_resource_provider(
        self,
        provider: str,
        name: str | None = None,
        parent_provider_id: str | None = None,
    ) -> dict:
        """Rename a resource provider or set its parent provider."""
        if not name and not parent_provider_id:
            raise ValueError("pass name and/or parent_provider_id to change")
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        # Placement requires the name in every update.
        if not name:
            name = conn.placement.get_resource_provider(provider_id).name
        body = {"name": name}
        if parent_provider_id:
            body["parent_provider_uuid"] = parent_provider_id
        # Raw request: the SDK update adds ``uuid`` to the body, which the
        # Placement schema rejects.
        response = conn.placement.put(
            f"/resource_providers/{provider_id}",
            json=body,
            microversion=_PARENT_MICROVERSION,
        )
        exceptions.raise_from_response(response)
        return _provider_view(ResourceProvider.existing(**response.json()))

    def delete_resource_provider(self, provider: str) -> None:
        """Delete a resource provider (no allocations or child providers)."""
        conn = get_openstack_conn()
        conn.placement.delete_resource_provider(
            _provider_id(conn, provider), ignore_missing=False
        )

    # ------------------------------------------------------------------
    # write: inventories, traits, aggregates
    # ------------------------------------------------------------------

    def set_resource_provider_inventory(
        self,
        provider: str,
        resource_class: str,
        total: int | None = None,
        reserved: int | None = None,
        min_unit: int | None = None,
        max_unit: int | None = None,
        step_size: int | None = None,
        allocation_ratio: float | None = None,
    ) -> dict:
        """Create or change the inventory of one resource class on a provider.

        Only the passed values change; ``total`` is required for a new
        inventory. nova-compute may overwrite the standard classes it reports.
        """
        passed = {
            "total": total,
            "reserved": reserved,
            "min_unit": min_unit,
            "max_unit": max_unit,
            "step_size": step_size,
            "allocation_ratio": allocation_ratio,
        }
        changes = {k: v for k, v in passed.items() if v is not None}
        if not changes:
            raise ValueError("pass at least one inventory value")
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        current = next(
            (
                i
                for i in conn.placement.resource_provider_inventories(
                    provider_id
                )
                if i.resource_class == resource_class
            ),
            None,
        )
        if current is None:
            if total is None:
                raise ValueError("total is required for a new inventory")
            changes.pop("total")
            result = conn.placement.create_resource_provider_inventory(
                provider_id, resource_class, total=total, **changes
            )
        else:
            # An update replaces the whole record: send the kept values too,
            # otherwise Placement resets them to its defaults.
            merged = {
                field: getattr(current, field)
                for field in _INVENTORY_FIELDS
                if getattr(current, field, None) is not None
            }
            merged.update(changes)
            result = conn.placement.update_resource_provider_inventory(
                resource_class,
                provider_id,
                resource_provider_generation=(
                    current.resource_provider_generation
                ),
                **merged,
            )
        return dict(
            _inventory_view(result),
            resource_class=resource_class,
            resource_provider_id=provider_id,
        )

    def delete_resource_provider_inventory(
        self,
        provider: str,
        resource_class: str,
    ) -> None:
        """Delete the inventory of one resource class from a provider."""
        conn = get_openstack_conn()
        conn.placement.delete_resource_provider_inventory(
            resource_class,
            _provider_id(conn, provider),
            ignore_missing=False,
        )

    def set_resource_provider_traits(
        self,
        provider: str,
        traits: list[str],
    ) -> dict:
        """Replace ALL traits of a resource provider (empty list removes them).

        Read the current set with get_resource_provider_traits first and send
        it back with your change.
        """
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        current = conn.placement.get_resource_provider_trait(provider_id)
        result = conn.placement.set_resource_provider_trait(
            current, traits=traits
        )
        return {
            "resource_provider_id": provider_id,
            "generation": result.resource_provider_generation,
            "traits": result.traits,
        }

    def set_resource_provider_aggregates(
        self,
        provider: str,
        aggregates: list[str],
    ) -> dict:
        """Replace ALL placement aggregates (IDs) of a resource provider."""
        conn = get_openstack_conn()
        provider_id = _provider_id(conn, provider)
        # The full resource carries the generation the update must send.
        current = conn.placement.get_resource_provider(provider_id)
        result = conn.placement.set_resource_provider_aggregates(
            current, *aggregates
        )
        return {
            "resource_provider_id": provider_id,
            "aggregates": result.aggregates,
        }

    def create_trait(self, name: str) -> dict:
        """Create a custom trait (the name must start with ``CUSTOM_``)."""
        conn = get_openstack_conn()
        conn.placement.create_trait(name)
        return {"name": name}

    def delete_trait(self, name: str) -> None:
        """Delete a custom trait that no resource provider uses."""
        conn = get_openstack_conn()
        conn.placement.delete_trait(name, ignore_missing=False)
