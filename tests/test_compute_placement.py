"""Aggregates, hypervisors, compute services and Placement tools.

The tools run against the *real* openstacksdk proxies; only the HTTP layer
is replaced. So these tests pin down what goes over the wire, including the
SDK's own translation of attribute names, query filters and microversions.
"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest
import requests
from fastmcp import Client
from fastmcp.exceptions import ToolError
from keystoneauth1 import session as ksa_session
from openstack.compute.v2 import _proxy as compute_proxy
from openstack.placement.v1 import _proxy as placement_proxy

from openstack_mcp_guarded.policy import Policy
from openstack_mcp_guarded.server import create_mcp

RP_ID = "00000000-0000-0000-0000-000000000001"
HV_ID = "00000000-0000-0000-0000-000000000002"
SERVICE_ID = "00000000-0000-0000-0000-000000000003"
AGG_UUID = "00000000-0000-0000-0000-000000000004"

PROVIDER = {"uuid": RP_ID, "name": "hv-1.example", "generation": 7}
AGGREGATE = {
    "id": 1,
    "uuid": AGG_UUID,
    "name": "ssd",
    "availability_zone": "az-1",
    "hosts": ["hv-1.example"],
    "metadata": {"disk": "ssd"},
}
SERVICE = {
    "id": SERVICE_ID,
    "binary": "nova-compute",
    "host": "hv-1.example",
    "zone": "az-1",
    "status": "enabled",
    "state": "up",
    "forced_down": False,
}

READ_TOOLS = (
    "get_aggregates",
    "get_aggregate_detail",
    "get_hypervisor_detail",
    "get_resource_providers",
    "get_resource_provider_detail",
    "get_resource_provider_inventories",
    "get_resource_provider_usages",
    "get_resource_provider_traits",
    "get_resource_provider_aggregates",
    "get_traits",
)
WRITE_TOOLS = (
    "create_aggregate",
    "update_aggregate",
    "delete_aggregate",
    "add_host_to_aggregate",
    "remove_host_from_aggregate",
    "set_aggregate_metadata",
    "enable_compute_service",
    "disable_compute_service",
    "set_compute_service_forced_down",
    "delete_compute_service",
    "create_resource_provider",
    "update_resource_provider",
    "delete_resource_provider",
    "set_resource_provider_inventory",
    "delete_resource_provider_inventory",
    "set_resource_provider_traits",
    "set_resource_provider_aggregates",
    "create_trait",
    "delete_trait",
)


class FakeApi:
    """Answers HTTP requests from a route table and records them."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], tuple[int, object]] = {}
        self.calls: list[NS] = []

    def on(self, method: str, path: str, body=None, status: int = 200) -> None:
        self.routes[(method, path)] = (status, body)

    def request(self, url, method, **kwargs):
        # The SDK joins some paths without the leading slash.
        url = "/" + url.lstrip("/")
        body = kwargs.get("json")
        if body is None and kwargs.get("data"):
            body = json.loads(kwargs["data"])
        self.calls.append(
            NS(
                method=method,
                path=url,
                params=dict(kwargs.get("params") or {}),
                body=body,
                microversion=kwargs.get("microversion"),
            )
        )
        status, payload = self.routes.get((method, url), (404, {}))
        response = requests.Response()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response._content = (
            b"" if payload is None else json.dumps(payload).encode()
        )
        return response

    def sent(self, method: str) -> list[NS]:
        return [c for c in self.calls if c.method == method]


def _proxy(module, service: str, api: FakeApi, maximum: tuple[int, int]):
    proxy = module.Proxy(
        session=ksa_session.Session(),
        service_type=service,
        endpoint_override=f"https://{service}.example",
    )
    endpoint = NS(
        min_microversion=(2, 1) if service == "compute" else (1, 0),
        max_microversion=maximum,
    )
    proxy.get_endpoint_data = lambda *a, **kw: endpoint
    proxy.request = api.request
    proxy._connection = None
    return proxy


@pytest.fixture(autouse=True)
def fake_clouds(monkeypatch):
    """Hermetic cloud catalogue (see test_server.py for rationale)."""
    import openstack.config.loader as _loader
    import openstack_mcp_server.tools.connection as _conn

    class FakeOpenStackConfig:
        cloud_config: dict = {"clouds": {"RegionOne": {}}}

        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def get_cloud_names(self) -> list[str]:
            return list(self.cloud_config["clouds"])

    monkeypatch.setattr(_conn, "OpenStackConfig", FakeOpenStackConfig)
    monkeypatch.setattr(_loader, "OpenStackConfig", FakeOpenStackConfig)


@pytest.fixture()
def nova_version() -> tuple[int, int]:
    return (2, 96)


@pytest.fixture()
def nova() -> FakeApi:
    return FakeApi()


@pytest.fixture()
def placement() -> FakeApi:
    api = FakeApi()
    api.on("GET", f"/resource_providers/{RP_ID}", PROVIDER)
    return api


@pytest.fixture()
def mcp(monkeypatch, nova, placement, nova_version):
    import openstack_mcp_guarded.extra_tools.compute_admin_tools as _admin
    import openstack_mcp_guarded.extra_tools.ops_tools as _ops
    import openstack_mcp_guarded.extra_tools.placement_tools as _placement
    from openstack_mcp_server.tools.connection import ConnectionManager

    conn = NS(
        compute=_proxy(compute_proxy, "compute", nova, nova_version),
        placement=_proxy(placement_proxy, "placement", placement, (1, 39)),
    )
    for module in (_admin, _ops, _placement):
        monkeypatch.setattr(module, "get_openstack_conn", lambda: conn)
    monkeypatch.setattr(ConnectionManager, "_cloud_name", "RegionOne")
    return create_mcp(
        policy=Policy(mode="custom", allow=("*",), source="test")
    )


async def call(mcp, tool: str, **arguments):
    async with Client(mcp) as client:
        result = await client.call_tool(tool, arguments)
    # structured_content keeps plain dicts / lists, unlike .data
    content = result.structured_content
    if content is None:
        return None
    return content.get("result", content)


# ---------------------------------------------------------------------------
# policy
# ---------------------------------------------------------------------------


async def test_read_only_policy_exposes_reads_only():
    mcp = create_mcp(policy=Policy(mode="read-only", source="test"))
    async with Client(mcp) as client:
        tools = {t.name for t in await client.list_tools()}

    assert set(READ_TOOLS) <= tools
    assert not set(WRITE_TOOLS) & tools


@pytest.mark.parametrize("tool", WRITE_TOOLS)
async def test_read_only_policy_hard_blocks_writes(tool):
    mcp = create_mcp(policy=Policy(mode="read-only", source="test"))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Blocked by mcp-openstack"):
            await client.call_tool(tool, {})


# ---------------------------------------------------------------------------
# hypervisors and compute services
# ---------------------------------------------------------------------------


async def test_get_hypervisors_maps_sdk_names(mcp, nova):
    nova.on(
        "GET",
        "/os-hypervisors/detail",
        {
            "hypervisors": [
                {
                    "id": HV_ID,
                    "hypervisor_hostname": "hv-1.example",
                    "memory_mb": 1024,
                    "vcpus": 8,
                    "service": {"host": "hv-1.example"},
                }
            ]
        },
    )
    [item] = await call(mcp, "get_hypervisors", with_servers=True)

    assert item["hypervisor_hostname"] == "hv-1.example"
    assert item["memory_mb"] == 1024
    assert item["vcpus"] == 8
    assert item["service"] == {"host": "hv-1.example"}
    assert nova.calls[0].params == {"with_servers": True}


async def test_get_hypervisor_uptime_new_nova(mcp, nova):
    nova.on(
        "GET",
        f"/os-hypervisors/{HV_ID}",
        {"hypervisor": {"id": HV_ID, "uptime": "up 3 days"}},
    )
    result = await call(mcp, "get_hypervisor_uptime", hypervisor_id=HV_ID)

    assert result["uptime"] == "up 3 days"
    assert len(nova.calls) == 1


@pytest.mark.parametrize("nova_version", [(2, 79)])
async def test_get_hypervisor_uptime_old_nova(mcp, nova):
    nova.on(
        "GET", f"/os-hypervisors/{HV_ID}", {"hypervisor": {"id": HV_ID}}
    )
    nova.on(
        "GET",
        f"/os-hypervisors/{HV_ID}/uptime",
        {"hypervisor": {"id": HV_ID, "uptime": "up 1 day"}},
    )
    result = await call(mcp, "get_hypervisor_uptime", hypervisor_id=HV_ID)

    assert result["uptime"] == "up 1 day"


async def test_get_hypervisor_detail_by_id(mcp, nova):
    nova.on(
        "GET",
        f"/os-hypervisors/{HV_ID}",
        {
            "hypervisor": {
                "id": HV_ID,
                "hypervisor_hostname": "hv-1.example",
                "uptime": "up 3 days",
            }
        },
    )
    result = await call(mcp, "get_hypervisor_detail", hypervisor=HV_ID)

    assert result["hypervisor_hostname"] == "hv-1.example"
    assert result["uptime"] == "up 3 days"


async def test_get_compute_services_maps_sdk_names(mcp, nova):
    nova.on(
        "GET",
        "/os-services",
        {"services": [dict(SERVICE, forced_down=True)]},
    )
    [item] = await call(mcp, "get_compute_services", host="hv-1.example")

    assert item["zone"] == "az-1"
    assert item["forced_down"] is True
    assert nova.calls[0].params == {"host": "hv-1.example"}


@pytest.mark.parametrize(
    ("tool", "current", "arguments", "body"),
    [
        (
            "enable_compute_service",
            {"status": "disabled"},
            {},
            {"status": "enabled"},
        ),
        (
            "disable_compute_service",
            {},
            {"reason": "maintenance"},
            {"status": "disabled", "disabled_reason": "maintenance"},
        ),
        (
            "set_compute_service_forced_down",
            {},
            {"forced_down": True},
            {"forced_down": True},
        ),
    ],
)
async def test_compute_service_changes(
    mcp, nova, tool, current, arguments, body
):
    service = dict(SERVICE, **current)
    nova.on("GET", "/os-services", {"services": [service]})
    nova.on("PUT", f"/os-services/{SERVICE_ID}", {"service": service})
    await call(mcp, tool, host="hv-1.example", **arguments)

    [put] = nova.sent("PUT")
    assert put.body == body


async def test_delete_compute_service(mcp, nova):
    nova.on("DELETE", f"/os-services/{SERVICE_ID}", status=204)
    await call(mcp, "delete_compute_service", service_id=SERVICE_ID)

    assert nova.sent("DELETE")[0].path == f"/os-services/{SERVICE_ID}"


# ---------------------------------------------------------------------------
# aggregates
# ---------------------------------------------------------------------------


async def test_get_aggregates_filters(mcp, nova):
    other = dict(AGGREGATE, id=2, name="hdd", hosts=[])
    nova.on("GET", "/os-aggregates", {"aggregates": [AGGREGATE, other]})

    result = await call(mcp, "get_aggregates", host="hv-1.example")

    assert result["total"] == 1
    assert result["items"][0]["name"] == "ssd"
    assert result["items"][0]["metadata"] == {"disk": "ssd"}


async def test_get_aggregate_detail_by_name(mcp, nova):
    nova.on("GET", "/os-aggregates", {"aggregates": [AGGREGATE]})

    result = await call(mcp, "get_aggregate_detail", aggregate="ssd")

    assert result["uuid"] == AGG_UUID


async def test_create_aggregate(mcp, nova):
    nova.on("POST", "/os-aggregates", {"aggregate": AGGREGATE})
    await call(mcp, "create_aggregate", name="ssd", availability_zone="az-1")

    assert nova.sent("POST")[0].body == {
        "aggregate": {"name": "ssd", "availability_zone": "az-1"}
    }


async def test_update_and_delete_aggregate(mcp, nova):
    nova.on("GET", "/os-aggregates/1", {"aggregate": AGGREGATE})
    nova.on("PUT", "/os-aggregates/1", {"aggregate": AGGREGATE})
    nova.on("DELETE", "/os-aggregates/1")

    await call(mcp, "update_aggregate", aggregate="1", name="nvme")
    await call(mcp, "delete_aggregate", aggregate="1")

    assert nova.sent("PUT")[0].body == {"aggregate": {"name": "nvme"}}
    assert nova.sent("DELETE")[0].path == "/os-aggregates/1"


@pytest.mark.parametrize(
    ("tool", "arguments", "body"),
    [
        (
            "add_host_to_aggregate",
            {"host": "hv-2.example"},
            {"add_host": {"host": "hv-2.example"}},
        ),
        (
            "remove_host_from_aggregate",
            {"host": "hv-1.example"},
            {"remove_host": {"host": "hv-1.example"}},
        ),
        (
            "set_aggregate_metadata",
            {"metadata": {"disk": "nvme", "old": None}},
            {"set_metadata": {"metadata": {"disk": "nvme", "old": None}}},
        ),
    ],
)
async def test_aggregate_actions(mcp, nova, tool, arguments, body):
    nova.on("GET", "/os-aggregates/1", {"aggregate": AGGREGATE})
    nova.on("POST", "/os-aggregates/1/action", {"aggregate": AGGREGATE})

    result = await call(mcp, tool, aggregate="1", **arguments)

    assert nova.sent("POST")[0].body == body
    assert result["name"] == "ssd"


# ---------------------------------------------------------------------------
# placement: read
# ---------------------------------------------------------------------------


async def test_get_resource_providers_sends_filters(mcp, placement):
    placement.on(
        "GET", "/resource_providers", {"resource_providers": [PROVIDER]}
    )
    result = await call(
        mcp,
        "get_resource_providers",
        required="HW_CPU_X86_AVX2",
        resources="VCPU:4",
    )

    assert result["items"][0]["id"] == RP_ID
    # one request: Placement rejects pagination parameters
    [get] = placement.calls
    assert get.params == {
        "required": "HW_CPU_X86_AVX2",
        "resources": "VCPU:4",
    }


async def test_resource_provider_by_name(mcp, placement):
    placement.on(
        "GET", "/resource_providers", {"resource_providers": [PROVIDER]}
    )
    result = await call(
        mcp, "get_resource_provider_detail", provider="hv-1.example"
    )

    assert result["id"] == RP_ID
    assert result["generation"] == 7


async def test_get_inventories_and_usages(mcp, placement):
    placement.on(
        "GET",
        f"/resource_providers/{RP_ID}/inventories",
        {
            "resource_provider_generation": 7,
            "inventories": {"VCPU": {"total": 8, "allocation_ratio": 4.0}},
        },
    )
    placement.on(
        "GET",
        f"/resource_providers/{RP_ID}/usages",
        {"resource_provider_generation": 7, "usages": {"VCPU": 2}},
    )
    inventories = await call(
        mcp, "get_resource_provider_inventories", provider=RP_ID
    )
    usages = await call(mcp, "get_resource_provider_usages", provider=RP_ID)

    assert inventories["inventories"][0]["resource_class"] == "VCPU"
    assert inventories["inventories"][0]["total"] == 8
    assert usages["usages"] == {"VCPU": 2}


async def test_get_provider_traits_and_aggregates(mcp, placement):
    placement.on(
        "GET",
        f"/resource_providers/{RP_ID}/traits",
        {"resource_provider_generation": 7, "traits": ["CUSTOM_A"]},
    )
    placement.on(
        "GET",
        f"/resource_providers/{RP_ID}/aggregates",
        {"resource_provider_generation": 7, "aggregates": [AGG_UUID]},
    )
    traits = await call(mcp, "get_resource_provider_traits", provider=RP_ID)
    aggregates = await call(
        mcp, "get_resource_provider_aggregates", provider=RP_ID
    )

    assert traits["traits"] == ["CUSTOM_A"]
    assert traits["generation"] == 7
    assert aggregates["aggregates"] == [AGG_UUID]


async def test_get_traits_sends_filters(mcp, placement):
    placement.on("GET", "/traits", {"traits": ["CUSTOM_A", "CUSTOM_B"]})

    result = await call(
        mcp, "get_traits", prefix="CUSTOM_", associated=True, limit=1
    )

    assert result["total"] == 2
    assert result["items"] == ["CUSTOM_A"]
    assert placement.calls[0].params == {
        "name": "startswith:CUSTOM_",
        "associated": "true",
    }


# ---------------------------------------------------------------------------
# placement: write
# ---------------------------------------------------------------------------


async def test_create_resource_provider(mcp, placement):
    placement.on("POST", "/resource_providers", PROVIDER)
    await call(mcp, "create_resource_provider", name="hv-1.example")

    assert placement.sent("POST")[0].body == {"name": "hv-1.example"}


async def test_update_resource_provider_keeps_name(mcp, placement):
    parent = "00000000-0000-0000-0000-000000000009"
    placement.on("PUT", f"/resource_providers/{RP_ID}", PROVIDER)

    await call(
        mcp,
        "update_resource_provider",
        provider=RP_ID,
        parent_provider_id=parent,
    )

    assert placement.sent("PUT")[0].body == {
        "name": "hv-1.example",
        "parent_provider_uuid": parent,
    }


async def test_delete_resource_provider(mcp, placement):
    placement.on("DELETE", f"/resource_providers/{RP_ID}", status=204)
    await call(mcp, "delete_resource_provider", provider=RP_ID)

    assert len(placement.sent("DELETE")) == 1


async def test_create_inventory(mcp, placement):
    base = f"/resource_providers/{RP_ID}/inventories"
    placement.on(
        "GET",
        base,
        {"resource_provider_generation": 7, "inventories": {}},
    )
    placement.on(
        "POST",
        base,
        {"resource_provider_generation": 8, "total": 4},
        status=201,
    )
    result = await call(
        mcp,
        "set_resource_provider_inventory",
        provider=RP_ID,
        resource_class="CUSTOM_GPU",
        total=4,
    )

    assert placement.sent("POST")[0].body == {
        "resource_class": "CUSTOM_GPU",
        "total": 4,
    }
    assert result["total"] == 4


async def test_update_inventory_keeps_other_values(mcp, placement):
    base = f"/resource_providers/{RP_ID}/inventories"
    placement.on(
        "GET",
        base,
        {
            "resource_provider_generation": 7,
            "inventories": {
                "VCPU": {"total": 8, "reserved": 1, "allocation_ratio": 4.0}
            },
        },
    )
    placement.on(
        "PUT",
        f"{base}/VCPU",
        {"resource_provider_generation": 8, "total": 8, "reserved": 2},
    )
    await call(
        mcp,
        "set_resource_provider_inventory",
        provider=RP_ID,
        resource_class="VCPU",
        reserved=2,
    )

    assert placement.sent("PUT")[0].body == {
        "resource_provider_generation": 7,
        "total": 8,
        "reserved": 2,
        "allocation_ratio": 4.0,
    }


async def test_new_inventory_requires_total(mcp, placement):
    placement.on(
        "GET",
        f"/resource_providers/{RP_ID}/inventories",
        {"resource_provider_generation": 7, "inventories": {}},
    )
    with pytest.raises(ToolError, match="total is required"):
        await call(
            mcp,
            "set_resource_provider_inventory",
            provider=RP_ID,
            resource_class="VCPU",
            reserved=1,
        )


async def test_delete_inventory(mcp, placement):
    path = f"/resource_providers/{RP_ID}/inventories/VCPU"
    placement.on("DELETE", path, status=204)

    await call(
        mcp,
        "delete_resource_provider_inventory",
        provider=RP_ID,
        resource_class="VCPU",
    )

    assert placement.sent("DELETE")[0].path == path


@pytest.mark.parametrize("traits", [["CUSTOM_B"], []])
async def test_set_provider_traits(mcp, placement, traits):
    path = f"/resource_providers/{RP_ID}/traits"
    placement.on(
        "GET",
        path,
        {"resource_provider_generation": 7, "traits": ["CUSTOM_A"]},
    )
    placement.on(
        "PUT", path, {"resource_provider_generation": 8, "traits": traits}
    )
    result = await call(
        mcp, "set_resource_provider_traits", provider=RP_ID, traits=traits
    )

    assert placement.sent("PUT")[0].body == {
        "resource_provider_generation": 7,
        "traits": traits,
    }
    assert result["generation"] == 8


async def test_set_provider_aggregates(mcp, placement):
    path = f"/resource_providers/{RP_ID}/aggregates"
    placement.on(
        "PUT",
        path,
        {"resource_provider_generation": 8, "aggregates": [AGG_UUID]},
    )
    await call(
        mcp,
        "set_resource_provider_aggregates",
        provider=RP_ID,
        aggregates=[AGG_UUID],
    )

    assert placement.sent("PUT")[0].body == {
        "aggregates": [AGG_UUID],
        "resource_provider_generation": 7,
    }


async def test_create_and_delete_trait(mcp, placement):
    placement.on("PUT", "/traits/CUSTOM_A", status=201)
    placement.on("DELETE", "/traits/CUSTOM_A", status=204)

    await call(mcp, "create_trait", name="CUSTOM_A")
    await call(mcp, "delete_trait", name="CUSTOM_A")

    assert [(c.method, c.path) for c in placement.calls] == [
        ("PUT", "/traits/CUSTOM_A"),
        ("DELETE", "/traits/CUSTOM_A"),
    ]


async def test_placement_errors_surface(mcp, placement):
    placement.on("DELETE", "/traits/CUSTOM_A", {}, status=409)

    with pytest.raises(ToolError):
        await call(mcp, "delete_trait", name="CUSTOM_A")
