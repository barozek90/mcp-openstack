"""Operational read tools + Heat orchestration tools.

Covers the day-2 operations surface that upstream 1.0.0 lacks:
keypairs, server groups, availability zones, hypervisors, compute
services, quotas, server actions/events, plus Heat stacks (read-only
view). Write tools follow the same convention: registered, but
hard-blocked by the default read-only policy.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP
from openstack import exceptions, utils

from openstack_mcp_server.tools.base import get_openstack_conn

from .helpers import (
    DEFAULT_LIMIT,
    _pick,
    envelope,
    paged_get,
    resolve_project_id,
    resolve_user_id,
)
from .views import hypervisor_view, service_view


class OpsTools:
    """Operational & orchestration tools on top of openstacksdk."""

    def register_tools(self, mcp: FastMCP) -> None:
        # read: compute ops
        mcp.tool()(self.get_keypairs)
        mcp.tool()(self.get_server_groups)
        mcp.tool()(self.get_availability_zones)
        mcp.tool()(self.get_hypervisors)
        mcp.tool()(self.get_hypervisor_uptime)
        mcp.tool()(self.get_compute_services)
        mcp.tool()(self.get_compute_quotas)
        mcp.tool()(self.get_server_actions)
        # read: heat
        mcp.tool()(self.get_heat_stacks)
        mcp.tool()(self.get_heat_stack_detail)
        mcp.tool()(self.get_heat_stack_resources)
        mcp.tool()(self.get_heat_stack_events)
        mcp.tool()(self.get_heat_stack_template)
        # write (blocked by default policy)
        mcp.tool()(self.create_keypair)
        mcp.tool()(self.delete_keypair)
        mcp.tool()(self.create_server_group)
        mcp.tool()(self.delete_server_group)
        mcp.tool()(self.create_heat_stack)
        mcp.tool()(self.update_heat_stack)
        mcp.tool()(self.delete_heat_stack)

    # ------------------------------------------------------------------
    # read: compute ops
    # ------------------------------------------------------------------

    def get_keypairs(
        self,
        name: str | None = None,
        user: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict:
        """List key pairs of the current user (limit=0: no limit).

        ``user`` (name or ID) lists that user's key pairs instead (admin).
        ``name`` filters by exact name.
        """
        conn = get_openstack_conn()
        query: dict[str, Any] = {}
        user_id = resolve_user_id(conn, user)
        if user_id:
            query["user_id"] = user_id
        # Nova has no server-side name filter for keypairs: filter here.
        return envelope(
            (
                _pick(
                    k, "id", "name", "fingerprint", "type", "user_id",
                    "created_at",
                )
                for k in conn.compute.keypairs(**query)
                if not name or getattr(k, "name", None) == name
            ),
            limit,
        )

    def get_server_groups(
        self,
        project: str | None = None,
        all_projects: bool = False,
        limit: int = DEFAULT_LIMIT,
    ) -> dict:
        """List server groups (affinity/anti-affinity scheduling).

        Without arguments only the current token's project is listed.
        ``project`` (name or ID) keeps one project's groups,
        ``all_projects=True`` lists every project's (admin).
        limit=0 means no limit.
        """
        conn = get_openstack_conn()
        project_id = resolve_project_id(conn, project)
        query: dict[str, Any] = {}
        if all_projects or project_id:
            query["all_projects"] = True
        # Nova can only widen the scope (all_projects); narrow it down here.
        return envelope(
            (
                _pick(
                    g, "id", "name", "policies", "members", "project_id",
                    "user_id",
                )
                for g in conn.compute.server_groups(**query)
                if not project_id or getattr(g, "project_id", None) == project_id
            ),
            limit,
        )

    def get_availability_zones(self, detailed: bool = False) -> list[dict]:
        """List compute availability zones (detailed=True adds host info, admin only)."""
        conn = get_openstack_conn()
        return [
            _pick(az, "zoneName", "zoneState", "hosts")
            for az in conn.compute.availability_zones(details=detailed)
        ]

    def get_hypervisors(
        self,
        hypervisor_hostname_pattern: str | None = None,
        with_servers: bool = False,
    ) -> list[dict]:
        """List hypervisors with state and CPU/memory/disk stats (admin only).

        ``with_servers=True`` adds the servers running on each hypervisor.
        Nova 2.88+ no longer reports the usage stats and ``cpu_info``, so
        these fields stay null there (Placement holds the capacity data).
        """
        conn = get_openstack_conn()
        query: dict[str, Any] = {}
        if hypervisor_hostname_pattern:
            query["hypervisor_hostname_pattern"] = hypervisor_hostname_pattern
        if with_servers:
            query["with_servers"] = True
        return [
            hypervisor_view(h)
            for h in conn.compute.hypervisors(details=True, **query)
        ]

    def get_hypervisor_uptime(self, hypervisor_id: str) -> dict:
        """Get uptime of a hypervisor (admin only)."""
        conn = get_openstack_conn()
        # Nova 2.88+ reports uptime in the hypervisor itself; the separate
        # uptime call only exists (and the SDK only allows it) below that.
        h = conn.compute.get_hypervisor(hypervisor_id)
        uptime = getattr(h, "uptime", None)
        if uptime is None and not utils.supports_microversion(
            conn.compute, "2.88"
        ):
            uptime = conn.compute.get_hypervisor_uptime(h).uptime
        return {
            "id": getattr(h, "id", None),
            "hypervisor_hostname": getattr(h, "name", None),
            "uptime": uptime,
        }

    def get_compute_services(
        self,
        binary: str | None = None,
        host: str | None = None,
    ) -> list[dict]:
        """List compute services (nova-compute, scheduler...) with status (admin only)."""
        conn = get_openstack_conn()
        query: dict[str, Any] = {}
        if binary:
            query["binary"] = binary
        if host:
            query["host"] = host
        return [service_view(s) for s in conn.compute.services(**query)]

    def get_compute_quotas(self, project_id: str, usage: bool = False) -> dict:
        """Get compute quotas for a project (ID or name), optionally with usage."""
        conn = get_openstack_conn()
        quota = conn.compute.get_quota_set(
            resolve_project_id(conn, project_id), usage=usage
        )
        return _pick(
            quota,
            "instances", "cores", "ram", "floating_ips", "fixed_ips",
            "security_groups", "security_group_rules", "key_pairs",
            "server_groups", "server_group_members", "total_instances_used",
            "total_cores_used", "total_ram_used",
        )

    def get_server_actions(self, server_id: str) -> list[dict]:
        """List lifecycle actions/events of a server (audit trail)."""
        conn = get_openstack_conn()
        return [
            _pick(
                a,
                "request_id", "action", "user_id", "project_id",
                "start_time", "finish_time", "message", "instance_id",
            )
            for a in conn.compute.server_actions(server_id)
        ]

    # ------------------------------------------------------------------
    # read: heat
    # ------------------------------------------------------------------

    def get_heat_stacks(
        self,
        status: str | None = None,
        name: str | None = None,
        project: str | None = None,
        all_projects: bool = False,
        limit: int = DEFAULT_LIMIT,
    ) -> dict:
        """List Heat stacks with optional status/name filters (limit=0: no limit).

        Without ``project``/``all_projects`` Heat's default scope applies
        (for an admin it may already cover other projects: check each
        item's project_id). ``project`` (name or ID) or ``all_projects=True``
        ask for Heat's ``global_tenant`` listing; when the cloud forbids it
        (policy ``stacks:global_index``) the default listing is used instead
        (filtered by ``project`` here) and the result carries a ``note``.
        """
        conn = get_openstack_conn()
        project_id = resolve_project_id(conn, project)
        params: dict[str, Any] = {}
        if status:
            params["status"] = status.upper()
        if name:
            params["name"] = name

        # Raw listing instead of ``conn.orchestration.stacks()``: the SDK
        # does not know ``global_tenant``, and its Stack resource exposes
        # the Heat fields under other names (name, status, created_at...),
        # which used to leave every field but the ID empty.
        rows: list[dict[str, Any]] | None = None
        note: str | None = None
        if all_projects or project_id:
            scoped = dict(params, global_tenant="true")
            if project_id:
                scoped["tenant"] = project_id
            try:
                rows = list(
                    paged_get(
                        conn.orchestration, "/stacks", "stacks", params=scoped
                    )
                )
            except exceptions.ForbiddenException:
                note = (
                    "Heat refused the global_tenant listing (policy "
                    "stacks:global_index); listed with the default scope "
                    "of this token instead."
                )
        if rows is None:
            rows = list(
                paged_get(conn.orchestration, "/stacks", "stacks", params=params)
            )
            if project_id:
                if any("project" in row for row in rows):
                    rows = [r for r in rows if r.get("project") == project_id]
                    note = (note or "") + " Filtered by project here."
                else:
                    note = (note or "") + (
                        " The response has no project field, so the list is"
                        " not filtered by project."
                    )
            note = note.strip() if note else note
        return envelope(
            (
                {
                    "id": row.get("id"),
                    "stack_name": row.get("stack_name"),
                    "stack_status": row.get("stack_status"),
                    "stack_status_reason": row.get("stack_status_reason"),
                    "description": row.get("description"),
                    "creation_time": row.get("creation_time"),
                    "updated_time": row.get("updated_time"),
                    "tags": row.get("tags"),
                    "project_id": row.get("project"),
                }
                for row in rows
            ),
            limit,
            note=note,
        )

    def get_heat_stack_detail(self, stack_id: str) -> dict:
        """Get detailed information about a stack (incl. outputs)."""
        conn = get_openstack_conn()
        stack = conn.orchestration.find_stack(
            stack_id, ignore_missing=False, resolve_outputs=True
        )
        return _pick(
            stack,
            "id", "stack_name", "stack_status", "stack_status_reason",
            "description", "creation_time", "updated_time", "tags",
            "parameters", "outputs", "capabilities", "notification_topics",
            "timeout_mins", "disable_rollback",
        )

    def get_heat_stack_resources(self, stack_id: str) -> list[dict]:
        """List resources of a stack."""
        conn = get_openstack_conn()
        return [
            _pick(
                r,
                "resource_name", "resource_type", "resource_status",
                "resource_status_reason", "physical_resource_id",
                "updated_time", "links",
            )
            for r in conn.orchestration.resources(stack_id)
        ]

    def get_heat_stack_events(
        self,
        stack_id: str,
        resource_name: str | None = None,
    ) -> list[dict]:
        """List events of a stack (optionally of a single resource)."""
        conn = get_openstack_conn()
        return [
            _pick(
                e,
                "id", "resource_name", "resource_type", "resource_status",
                "resource_status_reason", "event_time", "logical_resource_id",
            )
            for e in conn.orchestration.stack_events(
                stack_id, resource_name=resource_name
            )
        ]

    def get_heat_stack_template(self, stack_id: str) -> dict:
        """Get the template of a stack."""
        conn = get_openstack_conn()
        template = conn.orchestration.get_stack_template(stack_id)
        return {"template": template}

    # ------------------------------------------------------------------
    # write (blocked by the default read-only policy)
    # ------------------------------------------------------------------

    def create_keypair(self, name: str, key_type: str = "ssh") -> dict:
        """Create an SSH keypair (returns the private key ONCE)."""
        conn = get_openstack_conn()
        kp = conn.compute.create_keypair(name=name, type=key_type)
        return _pick(kp, "id", "name", "type", "fingerprint", "private_key")

    def delete_keypair(self, name: str) -> None:
        """Delete an SSH keypair."""
        conn = get_openstack_conn()
        conn.compute.delete_keypair(name, ignore_missing=False)

    def create_server_group(
        self,
        name: str,
        policies: list[str],
    ) -> dict:
        """Create a server group (policies: affinity/anti-affinity/soft-*, ...)."""
        conn = get_openstack_conn()
        group = conn.compute.create_server_group(name=name, policies=policies)
        return _pick(group, "id", "name", "policies", "members")

    def delete_server_group(self, server_group_id: str) -> None:
        """Delete a server group."""
        conn = get_openstack_conn()
        conn.compute.delete_server_group(server_group_id, ignore_missing=False)

    def create_heat_stack(
        self,
        stack_name: str,
        template: dict,
        environment: dict | None = None,
        parameters: dict | None = None,
        timeout_mins: int | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        """Create a Heat stack from a template dict (YAML parsed)."""
        conn = get_openstack_conn()
        attrs: dict[str, Any] = {
            "stack_name": stack_name,
            "template": template,
        }
        if environment is not None:
            attrs["environment"] = environment
        if parameters is not None:
            attrs["parameters"] = parameters
        if timeout_mins is not None:
            attrs["timeout_mins"] = timeout_mins
        if tags is not None:
            attrs["tags"] = tags
        stack = conn.orchestration.create_stack(**attrs)
        return _pick(stack, "id", "stack_name", "stack_status")

    def update_heat_stack(
        self,
        stack_id: str,
        template: dict,
        environment: dict | None = None,
        parameters: dict | None = None,
        timeout_mins: int | None = None,
    ) -> dict:
        """Update an existing Heat stack with a new template."""
        conn = get_openstack_conn()
        attrs: dict[str, Any] = {"template": template}
        if environment is not None:
            attrs["environment"] = environment
        if parameters is not None:
            attrs["parameters"] = parameters
        if timeout_mins is not None:
            attrs["timeout_mins"] = timeout_mins
        stack = conn.orchestration.update_stack(stack_id, **attrs)
        return _pick(stack, "id", "stack_name", "stack_status")

    def delete_heat_stack(self, stack_id: str) -> None:
        """Delete a Heat stack."""
        conn = get_openstack_conn()
        conn.orchestration.delete_stack(stack_id, ignore_missing=False)
