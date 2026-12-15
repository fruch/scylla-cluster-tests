import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from sdcm.provision.helpers import certificate


@pytest.fixture
def ca_files(tmp_path, monkeypatch):
    """Point the CA and truststore paths of the certificate module at a temporary directory."""
    monkeypatch.setattr(certificate, "CA_CERT_FILE", tmp_path / "ca.pem")
    monkeypatch.setattr(certificate, "CA_KEY_FILE", tmp_path / "ca.key")
    monkeypatch.setattr(certificate, "JKS_TRUSTSTORE_FILE", tmp_path / "truststore.jks")
    return tmp_path


def _ca_key(ca_dir):
    return serialization.load_pem_private_key(
        (ca_dir / "ca.key").read_bytes(), password=certificate.CA_DEFAULT_PASSWORD.encode()
    )


@pytest.mark.parametrize(
    "key_type, key_class, hash_class",
    [
        pytest.param("rsa", rsa.RSAPrivateKey, hashes.SHA256, id="rsa"),
        pytest.param("ecdsa-p384", ec.EllipticCurvePrivateKey, hashes.SHA384, id="ecdsa-p384"),
    ],
)
def test_certificates_follow_the_ca_key_type(ca_files, key_type, key_class, hash_class):
    """The CA, the certificate it signs and the CSR all use the key type and the hash of `tls_key_type`."""
    certificate._create_ca(key_type=key_type)
    certificate.create_certificate(
        ca_files / "db.crt",
        ca_files / "db.key",
        cname="node1",
        ca_cert_file=ca_files / "ca.pem",
        ca_key_file=ca_files / "ca.key",
        server_csr_file=ca_files / "db.csr",
        ip_addresses=["127.0.0.1"],
    )

    ca_key = _ca_key(ca_files)
    node_key = serialization.load_pem_private_key((ca_files / "db.key").read_bytes(), password=None)
    ca_cert = x509.load_pem_x509_certificate((ca_files / "ca.pem").read_bytes())
    node_cert = x509.load_pem_x509_certificate((ca_files / "db.crt").read_bytes())
    csr = x509.load_pem_x509_csr((ca_files / "db.csr").read_bytes())

    assert isinstance(ca_key, key_class)
    assert isinstance(node_key, key_class)
    if key_type == "ecdsa-p384":
        assert ca_key.curve.name == node_key.curve.name == "secp384r1"
    for signed in (ca_cert, node_cert, csr):
        assert isinstance(signed.signature_hash_algorithm, hash_class)
    node_cert.verify_directly_issued_by(ca_cert)


def test_ca_of_another_key_type_is_replaced(ca_files):
    """A CA left by a run with another `tls_key_type` is replaced, with its truststore and the node certificates
    it signed; a matching one is kept.
    """
    certificate._create_ca(key_type="rsa")
    (ca_files / "truststore.jks").write_bytes(b"truststore of the rsa CA")
    node_cert = ca_files / "node1" / "db.crt"
    node_cert.parent.mkdir()
    node_cert.write_bytes(b"certificate signed by the rsa CA")
    rsa_ca = (ca_files / "ca.pem").read_bytes()

    certificate._create_ca(key_type="rsa")
    assert (ca_files / "ca.pem").read_bytes() == rsa_ca
    assert (ca_files / "truststore.jks").exists()
    assert node_cert.exists()

    certificate._create_ca(key_type="ecdsa-p384")
    assert isinstance(_ca_key(ca_files), ec.EllipticCurvePrivateKey)
    assert not (ca_files / "truststore.jks").exists()
    assert not node_cert.exists()
