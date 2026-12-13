"""Signals and kills of scylla on the Docker backend, for images with and without supervisord."""

import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest

from sdcm.cluster_docker import DockerNode, ScyllaDockerCluster


@pytest.fixture()
def node():
    """A bare DockerNode: these methods only touch its remoter and its container."""
    docker_node = object.__new__(DockerNode)
    docker_node.remoter = MagicMock()
    return docker_node


@pytest.fixture()
def container_manager():
    """The ContainerManager of cluster_docker, mocked."""
    with patch("sdcm.cluster_docker.ContainerManager") as manager:
        yield manager


def test_signal_scylla_pid1_goes_through_the_host(node, container_manager):
    """Master images (scylladb/scylladb#31914): scylla is PID 1 and ignores SIGSTOP sent from inside."""
    node.remoter.run.return_value.stdout = "1\n"

    node.send_signal_to_scylla("SIGSTOP")

    container_manager.get_container.return_value.kill.assert_called_once_with(signal="SIGSTOP")
    node.remoter.sudo.assert_not_called()


def test_signal_scylla_under_supervisord_uses_pkill(node, container_manager):
    """Older images: supervisord is PID 1, scylla is its child and pkill reaches it."""
    node.remoter.run.return_value.stdout = "57\n"

    node.send_signal_to_scylla("SIGSTOP")

    node.remoter.sudo.assert_called_once_with("pkill --signal SIGSTOP -e scylla", timeout=60)
    container_manager.get_container.return_value.kill.assert_not_called()


def test_kill_scylla_kills_and_starts_the_container(node, container_manager):
    """No supervisord restarts scylla on master images, so the kill starts the container again."""
    with patch.object(DockerNode, "start_scylla_server") as start:
        node.kill_scylla()

    container_manager.get_container.return_value.kill.assert_called_once_with()
    container_manager.wait_for_status.assert_called_once_with(node, "node", status="exited")
    start.assert_called_once_with(verify_up_timeout=14400)


def test_node_setup_restarts_one_container_at_a_time():
    """Parallel restarts can swap the containers' IPs, so node_setup restarts them one by one,
    each after its peers are up: a node still joining gives up when a peer restarts.
    """
    cluster = MagicMock()
    cluster.test_config.REUSE_CLUSTER = False
    cluster.params.get.return_value = None
    cluster._node_setup_restart_lock = ScyllaDockerCluster._node_setup_restart_lock
    running, overlaps = [], []

    def restart(**_):
        running.append(1)
        overlaps.append(len(running) > 1)
        time.sleep(0.05)
        running.pop()

    nodes = [MagicMock(restart_scylla=MagicMock(side_effect=restart)) for _ in range(3)]
    cluster.nodes = nodes
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda n: ScyllaDockerCluster.node_setup(cluster, n), nodes))

    assert overlaps == [False, False, False]
    assert [n.wait_db_up.call_count for n in nodes] == [2, 2, 2]
