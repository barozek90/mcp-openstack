"""Output shapes of compute resources shared by several tool modules.

openstacksdk renames many REST fields (``hypervisor_hostname`` is ``name``,
``zone`` is ``availability_zone``...). The tools keep the REST names in
their output, so the translation lives here.
"""

from __future__ import annotations

from typing import Any

# output key -> attribute of the SDK resource
_HYPERVISOR_FIELDS = {
    "id": "id",
    "hypervisor_hostname": "name",
    "hypervisor_type": "hypervisor_type",
    "hypervisor_version": "hypervisor_version",
    "host_ip": "host_ip",
    "state": "state",
    "status": "status",
    "service": "service_details",
    "vcpus": "vcpus",
    "vcpus_used": "vcpus_used",
    "memory_mb": "memory_size",
    "memory_mb_used": "memory_used",
    "local_gb": "local_disk_size",
    "local_gb_used": "local_disk_used",
    "running_vms": "running_vms",
    "cpu_info": "cpu_info",
    "servers": "servers",
}

_SERVICE_FIELDS = {
    "id": "id",
    "binary": "binary",
    "host": "host",
    "zone": "availability_zone",
    "status": "status",
    "state": "state",
    "updated_at": "updated_at",
    "disabled_reason": "disabled_reason",
    "forced_down": "is_forced_down",
}


def _view(obj: Any, fields: dict[str, str]) -> dict[str, Any]:
    return {key: getattr(obj, attr, None) for key, attr in fields.items()}


def hypervisor_view(hypervisor: Any) -> dict[str, Any]:
    """Project a hypervisor resource into the tool output."""
    return _view(hypervisor, _HYPERVISOR_FIELDS)


def service_view(service: Any) -> dict[str, Any]:
    """Project a compute service resource into the tool output."""
    return _view(service, _SERVICE_FIELDS)
