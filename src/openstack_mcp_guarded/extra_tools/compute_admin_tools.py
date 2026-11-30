"""Compute administration: host aggregates, hypervisors, compute services.

Complements the listings in ``ops_tools`` (hypervisors, compute services)
with host aggregates, the hypervisor detail view and the write operations.
Everything here needs the admin role. Write tools are registered, but
hard-blocked by the default read-only policy.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from openstack_mcp_server.tools.base import get_openstack_conn

from .helpers import DEFAULT_LIMIT, _pick, envelope
from .views import hypervisor_view, service_view

_COMPUTE_BINARY = "nova-compute"


def _aggregate_view(aggregate: Any) -> dict[str, Any]:
    return _pick(
        aggregate,
        "id", "uuid", "name", "availability_zone", "hosts", "metadata",
        "created_at", "updated_at",
    )


def _find_aggregate(conn: Any, aggregate: str) -> Any:
    return conn.compute.find_aggregate(aggregate, ignore_missing=False)


class ComputeAdminTools:
    """Host aggregates, hypervisor detail and compute service management."""

    def register_tools(self, mcp: FastMCP) -> None:
        # read
        mcp.tool()(self.get_aggregates)
        mcp.tool()(self.get_aggregate_detail)
        mcp.tool()(self.get_hypervisor_detail)
        # write (blocked by default policy)
        mcp.tool()(self.create_aggregate)
        mcp.tool()(self.update_aggregate)
        mcp.tool()(self.delete_aggregate)
        mcp.tool()(self.add_host_to_aggregate)
        mcp.tool()(self.remove_host_from_aggregate)
        mcp.tool()(self.set_aggregate_metadata)
        mcp.tool()(self.enable_compute_service)
        mcp.tool()(self.disable_compute_service)
        mcp.tool()(self.set_compute_service_forced_down)
        mcp.tool()(self.delete_compute_service)

    # ------------------------------------------------------------------
    # read
    # ------------------------------------------------------------------

    def get_aggregates(
        self,
        name: str | None = None,
        host: str | None = None,
        availability_zone: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict:
        """List host aggregates with hosts and metadata (admin only).

        Filters match exactly: ``name``, ``host`` (aggregates containing that
        compute host) and ``availability_zone``. limit=0 means no limit.
        """
        conn = get_openstack_conn()
        # Nova has no server-side filters for aggregates: filter here.
        return envelope(
            (
                _aggregate_view(a)
                for a in conn.compute.aggregates()
                if (not name or a.name == name)
                and (not host or host in (a.hosts or []))
                and (
                    not availability_zone
                    or a.availability_zone == availability_zone
                )
            ),
            limit,
        )

    def get_aggregate_detail(self, aggregate: str) -> dict:
        """Get one host aggregate by name or ID (admin only)."""
        conn = get_openstack_conn()
        return _aggregate_view(_find_aggregate(conn, aggregate))

    def get_hypervisor_detail(self, hypervisor: str) -> dict:
        """Get one hypervisor by hostname or ID (admin only)."""
        conn = get_openstack_conn()
        found = conn.compute.find_hypervisor(hypervisor, ignore_missing=False)
        # Fetch by ID: the listing used for name lookups has no uptime.
        detail = conn.compute.get_hypervisor(found.id)
        return dict(
            hypervisor_view(detail), uptime=getattr(detail, "uptime", None)
        )

    # ------------------------------------------------------------------
    # write: aggregates
    # ------------------------------------------------------------------

    def create_aggregate(
        self,
        name: str,
        availability_zone: str | None = None,
    ) -> dict:
        """Create a host aggregate, optionally exposed as an availability zone."""
        conn = get_openstack_conn()
        attrs: dict[str, Any] = {"name": name}
        if availability_zone:
            attrs["availability_zone"] = availability_zone
        return _aggregate_view(conn.compute.create_aggregate(**attrs))

    def update_aggregate(
        self,
        aggregate: str,
        name: str | None = None,
        availability_zone: str | None = None,
    ) -> dict:
        """Rename a host aggregate or change its availability zone."""
        attrs: dict[str, Any] = {}
        if name:
            attrs["name"] = name
        if availability_zone:
            attrs["availability_zone"] = availability_zone
        if not attrs:
            raise ValueError("pass name and/or availability_zone to change")
        conn = get_openstack_conn()
        found = _find_aggregate(conn, aggregate)
        return _aggregate_view(
            conn.compute.update_aggregate(found.id, **attrs)
        )

    def delete_aggregate(self, aggregate: str) -> None:
        """Delete a host aggregate (it must have no hosts)."""
        conn = get_openstack_conn()
        found = _find_aggregate(conn, aggregate)
        conn.compute.delete_aggregate(found.id, ignore_missing=False)

    def add_host_to_aggregate(self, aggregate: str, host: str) -> dict:
        """Add a compute host to a host aggregate."""
        conn = get_openstack_conn()
        found = _find_aggregate(conn, aggregate)
        return _aggregate_view(
            conn.compute.add_host_to_aggregate(found.id, host)
        )

    def remove_host_from_aggregate(self, aggregate: str, host: str) -> dict:
        """Remove a compute host from a host aggregate."""
        conn = get_openstack_conn()
        found = _find_aggregate(conn, aggregate)
        return _aggregate_view(
            conn.compute.remove_host_from_aggregate(found.id, host)
        )

    def set_aggregate_metadata(
        self,
        aggregate: str,
        metadata: dict[str, str | None],
    ) -> dict:
        """Set metadata keys of a host aggregate (a null value removes the key).

        Keys that are not passed stay unchanged.
        """
        if not metadata:
            raise ValueError("metadata must contain at least one key")
        conn = get_openstack_conn()
        found = _find_aggregate(conn, aggregate)
        return _aggregate_view(
            conn.compute.set_aggregate_metadata(found.id, **metadata)
        )

    # ------------------------------------------------------------------
    # write: compute services
    # ------------------------------------------------------------------

    def enable_compute_service(
        self,
        host: str,
        binary: str = _COMPUTE_BINARY,
    ) -> dict:
        """Enable a compute service so the host can be scheduled to again."""
        conn = get_openstack_conn()
        service = conn.compute.enable_service(None, host=host, binary=binary)
        return service_view(service)

    def disable_compute_service(
        self,
        host: str,
        binary: str = _COMPUTE_BINARY,
        reason: str | None = None,
    ) -> dict:
        """Disable a compute service (no new servers are scheduled to the host)."""
        conn = get_openstack_conn()
        service = conn.compute.disable_service(
            None, host=host, binary=binary, disabled_reason=reason
        )
        return service_view(service)

    def set_compute_service_forced_down(
        self,
        host: str,
        forced_down: bool,
        binary: str = _COMPUTE_BINARY,
    ) -> dict:
        """Force a compute service down, or clear the flag.

        Force a host down only after it has been fenced: it allows evacuating
        its servers, and a host that still runs them can corrupt their disks.
        """
        conn = get_openstack_conn()
        conn.compute.update_service_forced_down(
            None, host=host, binary=binary, forced=forced_down
        )
        return {"host": host, "binary": binary, "forced_down": forced_down}

    def delete_compute_service(self, service_id: str) -> None:
        """Delete a compute service record (ID from get_compute_services).

        For nova-compute this also removes the host from its aggregates and
        deletes its Placement resource providers.
        """
        conn = get_openstack_conn()
        conn.compute.delete_service(service_id, ignore_missing=False)
