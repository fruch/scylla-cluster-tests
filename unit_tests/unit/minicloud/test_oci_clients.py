"""Tests for the OCI client plumbing that routes to minicloud via OCI_ENDPOINT_URL."""

from ipaddress import ip_network
from unittest.mock import patch

import pytest

from sdcm.utils.metaclasses import Singleton
from sdcm.utils.oci_region import OciRegion
from sdcm.utils.oci_utils import OciService

# the clients minicloud serves; Object Storage and Work Requests stay on real OCI
MINICLOUD_CLIENTS = [
    ("get_compute_client", "ComputeClient"),
    ("get_identity_client", "IdentityClient"),
    ("get_network_client", "VirtualNetworkClient"),
    ("get_block_storage_client", "BlockstorageClient"),
]


@pytest.fixture
def oci_service(monkeypatch):
    """A new OciService with a fake config, so no test reads the keystore."""
    monkeypatch.delitem(Singleton._instances, OciService, raising=False)
    service = OciService()
    service.__dict__["config"] = {"region": "us-ashburn-1"}
    return service


@pytest.mark.parametrize("getter, client_class", MINICLOUD_CLIENTS)
def test_minicloud_clients_go_to_the_region_path(oci_service, monkeypatch, getter, client_class):
    monkeypatch.setenv("OCI_ENDPOINT_URL", "http://localhost:5000/")
    with patch(f"sdcm.utils.oci_utils.{client_class}") as client:
        getattr(oci_service, getter)(region="eu-frankfurt-1")
        getattr(oci_service, getter)()

    assert client.call_args_list[0].kwargs["service_endpoint"] == "http://localhost:5000/oci/eu-frankfurt-1"
    assert client.call_args_list[0].args[0]["region"] == "eu-frankfurt-1"
    # no region: the config's default region
    assert client.call_args_list[1].kwargs["service_endpoint"] == "http://localhost:5000/oci/us-ashburn-1"


@pytest.mark.parametrize("getter, client_class", MINICLOUD_CLIENTS)
def test_clients_use_real_oci_without_endpoint(oci_service, getter, client_class):
    with patch(f"sdcm.utils.oci_utils.{client_class}") as client:
        getattr(oci_service, getter)(region="eu-frankfurt-1")

    assert "service_endpoint" not in client.call_args.kwargs


@pytest.mark.parametrize(
    "getter, client_class",
    [("get_object_storage_client", "ObjectStorageClient"), ("get_work_request_client", "WorkRequestClient")],
)
def test_services_minicloud_lacks_stay_on_real_oci(oci_service, monkeypatch, getter, client_class):
    monkeypatch.setenv("OCI_ENDPOINT_URL", "http://localhost:5000")
    with patch(f"sdcm.utils.oci_utils.{client_class}") as client:
        getattr(oci_service, getter)(region="eu-frankfurt-1")

    assert "service_endpoint" not in client.call_args.kwargs


def test_a_remote_oci_endpoint_is_not_minicloud(oci_service, monkeypatch):
    monkeypatch.setenv("OCI_ENDPOINT_URL", "https://iaas.us-ashburn-1.oraclecloud.com")
    with patch("sdcm.utils.oci_utils.ComputeClient") as client:
        oci_service.get_compute_client()

    assert "service_endpoint" not in client.call_args.kwargs


@pytest.mark.parametrize(
    "region, cidr",
    [("us-ashburn-1", "10.184.0.0/16"), ("us-phoenix-1", "10.185.0.0/16"), ("eu-frankfurt-1", "10.186.0.0/16")],
)
def test_minicloud_vcns_sit_in_the_routed_guest_range(monkeypatch, region, cidr):
    monkeypatch.setenv("OCI_ENDPOINT_URL", "http://localhost:5000")
    vcn = OciRegion(region).vcn_ipv4_cidr

    assert vcn == ip_network(cidr)
    assert vcn.subnet_of(ip_network("10.160.0.0/11"))


def test_real_oci_vcns_keep_their_cidr():
    assert OciRegion("eu-frankfurt-1").vcn_ipv4_cidr == ip_network("10.2.0.0/16")
