# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#
# See LICENSE for more details.
#
# Copyright (c) 2026 ScyllaDB

"""`availability_zone: '*'`: the backend picks the zone, on AWS, GCE, Azure and OCI."""

from unittest.mock import patch

import pytest

from sdcm.provision.aws.az_resolver import AZResolver, NoValidAvailabilityZoneError
from sdcm.provision.common.az_wildcard import fill_az_slots, resolve_backend_az_wildcards
from sdcm.provision.gce.zone_resolver import GceAZResolver
from sdcm.provision.gce.zone_resolver import NoValidAvailabilityZoneError as GceNoValidAvailabilityZoneError
from sdcm.sct_config import SCTConfiguration
from unit_tests.lib.dot_dict import DotDict
from unit_tests.unit.provisioner.test_az_resolver import _make_params as _aws_params
from unit_tests.unit.provisioner.test_gce_zone_resolver import _make_params as _gce_params


@pytest.mark.parametrize(
    "configured, candidates, expected",
    [
        (["*"], ["c", "a"], ["c"]),
        (["*", "*", "*"], ["a", "b", "c", "d"], ["a", "b", "c"]),
        (["a", "*"], ["b", "a", "c"], ["a", "b"]),
        (["*", "a"], ["a", "b"], ["a", "b"]),
        (["x", "*"], ["a", "b"], ["a", "b"]),
        (["*", "*", "*"], ["a", "b"], ["a", "b"]),
    ],
)
def test_fill_az_slots(configured, candidates, expected):
    """Named candidates keep their place, every other slot takes the next unused candidate, all distinct."""
    assert fill_az_slots(configured, candidates) == expected


@pytest.fixture(name="aws_azs")
def aws_azs_fixture():
    """Patch AwsRegion so AZs a, b, c and d offer every required instance type."""
    with patch("sdcm.provision.aws.az_resolver.AwsRegion") as mock_cls:
        mock_cls.return_value.get_common_availability_zones.return_value = [
            "us-east-1a",
            "us-east-1b",
            "us-east-1c",
            "us-east-1d",
        ]
        yield mock_cls.return_value


@pytest.mark.parametrize(
    "configured, expected",
    [("*", "a"), ("*,*,*", "a,b,c"), ("c,*", "c,a"), ("*,d", "d,a")],
)
def test_aws_resolves_wildcards(aws_azs, configured, expected):
    """Wildcard slots take the supported AZs in order, around the named ones."""
    params = _aws_params(availability_zone=configured)
    AZResolver(params).resolve()
    assert params["availability_zone"] == expected


def test_aws_wildcard_resolves_with_the_upfront_filter_disabled(aws_azs):
    """The filter is optional, a concrete AZ is not: a wildcard is resolved anyway."""
    params = _aws_params(availability_zone="*", pre_filter_unavailable_availability_zones=False)
    AZResolver(params).resolve()
    assert params["availability_zone"] == "a"


def test_aws_named_az_is_left_alone_with_the_upfront_filter_disabled(aws_azs):
    """Without a wildcard, a disabled filter still means no lookup and no change."""
    params = _aws_params(availability_zone="d", pre_filter_unavailable_availability_zones=False)
    AZResolver(params).resolve()
    assert params["availability_zone"] == "d"
    aws_azs.get_common_availability_zones.assert_not_called()


def test_aws_wildcard_takes_the_best_scoring_az(aws_azs):
    """With spot scoring on, a wildcard takes the best-scoring AZ."""
    params = _aws_params(availability_zone="*", instance_provision="spot", use_spot_placement_scores=True)
    with patch("sdcm.provision.aws.az_resolver.rank_az_letters_for_roles", return_value=["c", "a", "b", "d"]):
        AZResolver(params).resolve()
    assert params["availability_zone"] == "c"


def test_aws_named_az_still_wins_over_the_score(aws_azs):
    """A named AZ keeps its slot whatever the score; only the wildcard follows it."""
    params = _aws_params(availability_zone="a,*", instance_provision="spot", use_spot_placement_scores=True)
    with patch("sdcm.provision.aws.az_resolver.rank_az_letters_for_roles", return_value=["c", "b", "a", "d"]):
        AZResolver(params).resolve()
    assert params["availability_zone"] == "a,c"


def test_aws_too_many_wildcards_fail(aws_azs):
    """More wildcards than supported AZs fails instead of building fewer racks."""
    aws_azs.get_common_availability_zones.return_value = ["us-east-1a", "us-east-1b"]
    params = _aws_params(availability_zone="*,*,*")
    with pytest.raises(NoValidAvailabilityZoneError, match="requests 3 AZ"):
        AZResolver(params).resolve()


def test_aws_wildcard_without_a_region_fails():
    """A wildcard with no region to look in fails clearly rather than reaching EC2 as '*'."""
    params = _aws_params(availability_zone="*", region_name="")
    with pytest.raises(NoValidAvailabilityZoneError, match="no region"):
        AZResolver(params).resolve()


@pytest.fixture(name="gce_zones")
def gce_zones_fixture():
    """Patch GceZoneResolver so zones b, c and d of every region support the machine types."""
    with patch("sdcm.provision.gce.zone_resolver.GceZoneResolver") as mock_cls:
        resolver = mock_cls.return_value
        resolver.get_zones_for_region.side_effect = lambda region: [f"{region}-{x}" for x in "bcd"]
        resolver.get_common_zones.side_effect = lambda region, machine_types, preferred_zones=None: [
            f"{region}-{x}" for x in "bcd"
        ]
        yield resolver


def test_gce_lone_wildcard_takes_the_unset_path(gce_zones):
    """A lone '*' is the same as an unset value: a random valid zone without advice."""
    params = _gce_params(availability_zone="*")
    with patch("sdcm.provision.gce.zone_resolver.random.choice", return_value="c") as choice:
        GceAZResolver(params).resolve()
    choice.assert_called_once_with(["b", "c", "d"])
    assert params["availability_zone"] == "c"


@pytest.mark.parametrize("configured, expected", [("*,*,*", "b,c,d"), ("d,*", "d,b")])
def test_gce_resolves_wildcards(gce_zones, configured, expected):
    """Wildcard slots take the supported zones in order, around the named ones."""
    params = _gce_params(availability_zone=configured)
    GceAZResolver(params).resolve()
    assert params["availability_zone"] == expected


def test_gce_too_many_wildcards_fail(gce_zones):
    """More wildcards than supported zones fails instead of building fewer racks."""
    params = _gce_params(availability_zone="*,*,*,*")
    with pytest.raises(GceNoValidAvailabilityZoneError, match="requests 4 zone"):
        GceAZResolver(params).resolve()


@pytest.mark.parametrize("backend, expected", [("azure", ""), ("oci", "a")])
def test_azure_and_oci_resolve_a_lone_wildcard_to_their_default(backend, expected):
    """A lone '*' becomes the backend default: no zone on Azure (Azure places the VMs), AD-1 on OCI."""
    params = DotDict({"cluster_backend": backend, "availability_zone": "*"})
    resolve_backend_az_wildcards(params)
    assert params["availability_zone"] == expected


def test_named_azs_are_not_touched_by_backend_resolution():
    """Without a wildcard nothing is looked up or changed."""
    params = DotDict({"cluster_backend": "oci", "availability_zone": "a,b"})
    resolve_backend_az_wildcards(params)
    assert params["availability_zone"] == "a,b"


@pytest.mark.parametrize(
    "backend, extra, error",
    [
        ("aws", {}, None),
        ("gce", {}, None),
        ("azure", {}, "several zones on the 'azure' backend"),
        ("oci", {}, "several zones on the 'oci' backend"),
        ("azure", {"availability_zone": "*"}, None),
        ("oci", {"availability_zone": "*"}, None),
        ("docker", {}, "'docker' backend"),
        ("k8s-eks", {}, "'k8s-eks' backend"),
        ("xcloud", {}, "'xcloud' backend"),
        ("aws", {"use_dedicated_host": True}, "use_dedicated_host"),
        ("aws", {"emr_release_label": "emr-7.0.0"}, "EMR"),
        ("aws", {"simulated_racks": 3}, "simulated_racks: 3"),
        ("aws", {"simulated_racks": 0}, None),
        ("aws", {"availability_zone": "*", "simulated_racks": 3}, None),
    ],
)
def test_config_validation_of_wildcards(backend, extra, error):
    """Config validation rejects '*' wherever no resolver runs before the AZ is used."""
    config = DotDict({"availability_zone": "a,*", **extra})
    if error:
        with pytest.raises(ValueError, match=error):
            SCTConfiguration._validate_availability_zone_wildcard(config, backend)
    else:
        SCTConfiguration._validate_availability_zone_wildcard(config, backend)
