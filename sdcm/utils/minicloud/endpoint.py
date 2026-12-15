"""Minicloud endpoint resolution — the bottom of the package's dependency graph.

Only stdlib imports allowed here: ``MinicloudConfig._resolve_port`` (config.py) needs
``get_minicloud_endpoint``, and everything else in the package imports config, so this
module must not import anything from the package.
"""

import os
import sys
from urllib.parse import urlparse

# AirPlay Receiver holds port 5000 on macOS.
MINICLOUD_PORT = 5050 if sys.platform == "darwin" else 5000
MINICLOUD_GUEST_CA_URL = "http://169.254.169.254/minicloud/ca.pem"
# the Azure SDK refuses plain http, so minicloud serves its Azure API over TLS on a separate port
MINICLOUD_TLS_PORT = 5443
# slot N uses the API port 5000+N and the TLS port 5443+N: 5001-5099 and 5444-5542 do not overlap
MINICLOUD_SLOT_MAX = 99
MINICLOUD_SLOT_PORT_BASE = 5000
# guest HTTP and TLS ports of a minicloud in its own namespace. The defaults, 5080 and 5444, can
# clash with the slot ports above, so these two are outside the slot ranges
MINICLOUD_NETNS_GUEST_HTTP_PORT = 5980
MINICLOUD_NETNS_GUEST_TLS_PORT = 5981
# fixed fake Azure identity that minicloud accepts
MINICLOUD_AZURE_SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
MINICLOUD_AZURE_TENANT = "00000000-0000-0000-0000-000000000000"
MINICLOUD_AZURE_CLIENT_ID = "minicloud"
MINICLOUD_AZURE_CLIENT_SECRET = "minicloud"
AZURE_BACKENDS = ("azure",)
# The variables that point SCT and its cloud SDKs at minicloud.
SCT_ENDPOINT_ENV_VARS = ("AWS_ENDPOINT_URL", "GCE_ENDPOINT_URL", "AZURE_ENDPOINT_URL", "SCT_MINICLOUD_ENDPOINT_URL")


class MinicloudActivationError(RuntimeError):
    """Raised when an Azure client would be built before minicloud is activated."""


def get_minicloud_azure_endpoint() -> str | None:
    """AZURE_ENDPOINT_URL when it points at minicloud (localhost), else None."""
    azure_endpoint = os.environ.get("AZURE_ENDPOINT_URL", "")
    if azure_endpoint and "localhost" in azure_endpoint:
        return azure_endpoint
    return None


def get_minicloud_slot(params=None) -> int | None:
    """Get the minicloud slot of this run, or None when the run has no slot.

    Slots let several minicloud tests share one host. Slot N uses the container minicloud-N, the
    API port 5000+N and the TLS port 5443+N. The bash and Groovy steps repeat this rule, so change
    them together. The minicloud_slot param wins over SCT_MINICLOUD_SLOT.
    """
    value = params.get("minicloud_slot") if params is not None else None
    if not isinstance(value, (int, str)) or value == "":
        value = os.environ.get("SCT_MINICLOUD_SLOT", "")
    if value == "":
        return None

    try:
        slot = int(value)
    except TypeError, ValueError:
        slot = 0

    if not 1 <= slot <= MINICLOUD_SLOT_MAX:
        raise ValueError(f"minicloud_slot={value!r} is not valid: use a number from 1 to {MINICLOUD_SLOT_MAX}")

    return slot


def is_minicloud_active(params=None) -> bool:
    """Check if minicloud mode is active based on env vars or SCT config.

    ``params`` is optional because some call sites (log collector, cluster teardown) have
    no SCTConfiguration to hand. Pass it wherever one is available: the
    ``minicloud_endpoint_url`` param is the only way a test-case yaml can turn minicloud on,
    and while this looked at the environment alone, a yaml-only setup silently provisioned
    against the real cloud instead.

    Note: ``MINICLOUD_DOCKER`` (the image override) deliberately does NOT activate
    minicloud — selecting an image and redirecting a run are separate decisions. The
    scripts/ wrappers export ``SCT_MINICLOUD_ENDPOINT_URL`` explicitly to activate. A slot
    (``minicloud_slot``) also turns minicloud on: see get_minicloud_slot().
    """
    aws_endpoint = os.environ.get("AWS_ENDPOINT_URL", "")
    if aws_endpoint and "localhost" in aws_endpoint:
        return True

    gce_endpoint = os.environ.get("GCE_ENDPOINT_URL", "")
    if gce_endpoint and "localhost" in gce_endpoint:
        return True

    if get_minicloud_azure_endpoint():
        return True

    if os.environ.get("SCT_MINICLOUD_ENDPOINT_URL", ""):
        return True

    if get_minicloud_slot(params) is not None:
        return True

    return bool(params is not None and params.get("minicloud_endpoint_url"))


def get_minicloud_endpoint(params=None) -> str:
    """Get the minicloud endpoint URL.

    Reads the same sources as is_minicloud_active(), including the localhost
    condition on the SDK endpoint overrides: a host that exports a real-cloud
    AWS_ENDPOINT_URL must not hijack the endpoint of a yaml-activated run, and
    GCE_ENDPOINT_URL activates minicloud too, so it has to resolve here as well.
    AZURE_ENDPOINT_URL is skipped by design: it names the HTTPS Azure API on the
    TLS port, not this HTTP endpoint (see get_minicloud_tls_endpoint()).

    With a slot, the default is the slot's port, and an explicit endpoint on another port is
    an error: the run must not use another slot's minicloud or fall back to port 5000.
    """
    endpoint = _explicit_minicloud_endpoint(params)
    slot = get_minicloud_slot(params)
    if slot is None:
        return endpoint or f"http://localhost:{MINICLOUD_PORT}"

    slot_port = MINICLOUD_SLOT_PORT_BASE + slot
    if not endpoint:
        return f"http://localhost:{slot_port}"

    if urlparse(endpoint).port != slot_port:
        raise ValueError(
            f"minicloud endpoint {endpoint} does not agree with minicloud_slot={slot}, "
            f"whose API port is {slot_port}: remove the endpoint or the slot"
        )

    return endpoint


def _explicit_minicloud_endpoint(params=None) -> str:
    """Get the endpoint that the environment or the params set, or ''."""
    endpoint = os.environ.get("SCT_MINICLOUD_ENDPOINT_URL", "")
    if endpoint:
        return endpoint
    for sdk_endpoint_var in ("AWS_ENDPOINT_URL", "GCE_ENDPOINT_URL"):
        endpoint = os.environ.get(sdk_endpoint_var, "")
        if endpoint and "localhost" in endpoint:
            return endpoint
    if params is not None and (endpoint := params.get("minicloud_endpoint_url")):
        return endpoint
    return ""


def get_minicloud_netns_container(params=None) -> str:
    """Name of the minicloud container whose network namespace this run lives in, or ''.

    With ``minicloud_own_netns`` the container owns its network namespace: its TUN, its guest
    routes and NAT are private to it, so several emulators can run on one host with the same
    guest addresses. The guests are then reachable only from inside that namespace, so hydra and
    the sibling containers SCT starts (vector) join it. Read from the environment like the
    endpoint, because the code that needs it (vector, hydra) has no SCTConfiguration.

    A slot always gives minicloud-<slot>, also when ``minicloud_own_netns`` has its default
    false. A slot with another container name is an error, because the bash steps know only
    minicloud-<slot>.
    """
    if (slot := get_minicloud_slot(params)) is not None:
        slot_name = f"minicloud-{slot}"
        names = {params.get("minicloud_container_name") if params is not None else None}
        names.add(os.environ.get("SCT_MINICLOUD_CONTAINER_NAME"))
        if other := sorted(name for name in names if name and name not in ("minicloud", slot_name)):
            raise ValueError(
                f"minicloud_container_name={other[0]!r} does not agree with minicloud_slot={slot}: "
                f"a slot always uses the container {slot_name}"
            )
        return slot_name

    own_netns = params.get("minicloud_own_netns") if params is not None else None
    if own_netns is None:
        own_netns = os.environ.get("SCT_MINICLOUD_OWN_NETNS", "").lower() in ("1", "true", "yes")
    if not own_netns:
        return ""
    name = params.get("minicloud_container_name") if params is not None else None
    return name or os.environ.get("SCT_MINICLOUD_CONTAINER_NAME") or "minicloud"


def get_minicloud_tls_endpoint(endpoint: str | None = None) -> str:
    """Get minicloud's Azure HTTPS endpoint: a localhost AZURE_ENDPOINT_URL, else the HTTP host on the TLS port."""
    slot = get_minicloud_slot()
    tls_port = MINICLOUD_TLS_PORT if slot is None else MINICLOUD_TLS_PORT + slot
    if azure_endpoint := get_minicloud_azure_endpoint():
        if slot is not None and urlparse(azure_endpoint).port != tls_port:
            raise ValueError(
                f"AZURE_ENDPOINT_URL {azure_endpoint} does not agree with minicloud_slot={slot}, "
                f"whose TLS port is {tls_port}: remove the endpoint or the slot"
            )
        return azure_endpoint

    return f"https://{urlparse(endpoint or get_minicloud_endpoint()).hostname}:{tls_port}"
