"""Anchoring the audit chain: signatures, RFC 3161 time stamps, truncation detection, trust."""

import base64
import hashlib
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
import pytest
from asn1crypto import algos, cms, tsp
from asn1crypto import x509 as ax
from coremesh import anchoring as core_anchoring
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from riskmesh.config import load_settings
from riskmesh.domain import anchoring
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import AuditAnchor, AuditEntry

STAMPED = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


class Authority:
    """A test CA with a time-stamping certificate: makes real, signed RFC 3161 tokens (ECDSA P-256 or RSA)."""

    def __init__(self, name: str = "Test TSA", eku: bool = True,
                 valid_from: datetime = datetime(2026, 1, 1, tzinfo=timezone.utc), use_rsa: bool = False):
        self.use_rsa = use_rsa
        self.ca_key = ec.generate_private_key(ec.SECP256R1())
        self.ca = (x509.CertificateBuilder().subject_name(_name(f"{name} CA")).issuer_name(_name(f"{name} CA"))
                   .public_key(self.ca_key.public_key()).serial_number(1)
                   .not_valid_before(valid_from).not_valid_after(valid_from + timedelta(days=3650))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                   .sign(self.ca_key, hashes.SHA256()))
        self.key = (rsa.generate_private_key(public_exponent=65537, key_size=2048) if use_rsa
                    else ec.generate_private_key(ec.SECP256R1()))
        builder = (x509.CertificateBuilder().subject_name(_name(name)).issuer_name(self.ca.subject)
                   .public_key(self.key.public_key()).serial_number(2)
                   .not_valid_before(valid_from).not_valid_after(valid_from + timedelta(days=365)))
        if eku:
            builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), critical=True)
        self.cert = builder.sign(self.ca_key, hashes.SHA256())

    def ca_file(self, folder) -> str:
        path = folder / f"ca-{id(self)}.pem"
        path.write_bytes(self.ca.public_bytes(serialization.Encoding.PEM))
        return str(path)

    def token(self, digest: bytes, nonce=None, when: datetime = STAMPED, *, cert_hash: Optional[bytes] = None,
              attr_digest: Optional[bytes] = None, flip_signature: bool = False, signer_cert=None) -> bytes:
        info = tsp.TSTInfo({
            "version": "v1", "policy": "1.2.3.4", "serial_number": 7,
            "message_imprint": tsp.MessageImprint({"hash_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
                                                   "hashed_message": digest}),
            "gen_time": when, "nonce": nonce,
        })
        econtent = info.dump()
        cert_der = (signer_cert or self.cert).public_bytes(serialization.Encoding.DER)
        attrs = cms.CMSAttributes([
            cms.CMSAttribute({"type": "content_type", "values": ["tst_info"]}),
            cms.CMSAttribute({"type": "message_digest", "values": [attr_digest or hashlib.sha256(econtent).digest()]}),
            cms.CMSAttribute({"type": "signing_certificate_v2", "values": [tsp.SigningCertificateV2(
                {"certs": [{"cert_hash": cert_hash or hashlib.sha256(cert_der).digest()}]})]}),
        ])
        if self.use_rsa:
            signature = self.key.sign(attrs.dump(), padding.PKCS1v15(), hashes.SHA256())
        else:
            signature = self.key.sign(attrs.dump(), ec.ECDSA(hashes.SHA256()))
        if flip_signature:
            signature = signature[:-1] + bytes([signature[-1] ^ 1])
        acert = ax.Certificate.load(cert_der)
        signer = cms.SignerInfo({
            "version": "v1",
            "sid": cms.SignerIdentifier({"issuer_and_serial_number": cms.IssuerAndSerialNumber(
                {"issuer": acert.issuer, "serial_number": acert.serial_number})}),
            "digest_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
            "signed_attrs": attrs,
            "signature_algorithm": algos.SignedDigestAlgorithm(
                {"algorithm": "sha256_rsa" if self.use_rsa else "sha256_ecdsa"}),
            "signature": signature,
        })
        signed = cms.SignedData({
            "version": "v3", "digest_algorithms": [algos.DigestAlgorithm({"algorithm": "sha256"})],
            "encap_content_info": cms.EncapsulatedContentInfo(
                {"content_type": "tst_info", "content": cms.ParsableOctetString(econtent)}),
            "certificates": [acert],
            "signer_infos": [signer],
        })
        return cms.ContentInfo({"content_type": "signed_data", "content": signed}).dump()


def unsigned_token(digest: bytes, nonce=None, when: datetime = STAMPED) -> bytes:
    """What the old checks accepted: right hash, no signer, no certificate - and any date."""
    info = tsp.TSTInfo({
        "version": "v1", "policy": "1.2.3.4", "serial_number": 7,
        "message_imprint": tsp.MessageImprint({"hash_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
                                               "hashed_message": digest}),
        "gen_time": when, "nonce": nonce,
    })
    signed = cms.SignedData({
        "version": "v3", "digest_algorithms": [algos.DigestAlgorithm({"algorithm": "sha256"})],
        "encap_content_info": cms.EncapsulatedContentInfo({"content_type": "tst_info", "content": info}),
        "signer_infos": [],
    })
    return cms.ContentInfo({"content_type": "signed_data", "content": signed}).dump()


@pytest.fixture(scope="module")
def tsa():
    return Authority()


def serve(monkeypatch, authority, calls=None):
    """httpx.post answers time-stamp requests as `authority`."""
    def post(url, content, timeout, headers):
        req = tsp.TimeStampReq.load(content)
        if calls is not None:
            calls.append(url)
        digest = req["message_imprint"]["hashed_message"].native
        token = authority.token(digest, req["nonce"].native) if authority else unsigned_token(digest, req["nonce"].native)
        reply = tsp.TimeStampResp({"status": {"status": "granted"}, "time_stamp_token": cms.ContentInfo.load(token)})
        return httpx.Response(200, content=reply.dump(), request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", post)


@pytest.fixture
def key(tmp_path):
    path, kid = anchoring.generate_key(tmp_path / "audit-key.pem")
    return str(path), kid


@pytest.fixture
def ed_key(tmp_path):
    """An Ed25519 key alone, as `keygen` made them before anchors were signed hybrid."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    path = tmp_path / "old-key.pem"
    path.write_bytes(Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(path)


def made_as_before(svc, monkeypatch):
    """Anchors made from now on are stored as before their ANCHOR entry kept the record's fingerprint."""
    def store(anchor):
        svc.repo.save(anchor)
        svc._audit("ANCHOR", anchor.kind, anchor.id, anchoring.describe(anchor.to_dict()),
                   changes={"anchored_seq": [None, anchor.seq], "anchored_hash": [None, anchor.head_hash]})
    monkeypatch.setattr(svc, "_store_anchor", store)


def anchor_errors(svc):
    return {e["error"] for e in svc.verify_audit()["anchor_errors"]}


def _fingerprint(path: str) -> str:
    return anchoring.key_fingerprint(anchoring.public_pem(anchoring.load_private_key(path)))


# -- signatures ---------------------------------------------------------------------------

def test_signed_anchor_verifies_and_detects_truncation(svc, key):
    svc.anchor_key_path = key[0]
    for name in ("A", "B", "C"):
        svc.create_person(name)
    anchor = svc.create_anchor("test")
    assert anchor.key_id == key[1] and anchor.seq == 3 and anchor.signature
    result = svc.verify_audit()
    # our own signing key is trusted: it signs our anchors anyway
    assert result["ok"] and result["anchors"][0]["verified"] and not result["anchor_warnings"]
    assert svc.list_audit(limit=1)[0].action == "ANCHOR"

    if type(svc.repo).__name__ == "SqlRepository":
        return  # entries cannot be deleted there at all
    # remove the newest entries: the chain alone would still look fine ...
    for e in sorted(svc.repo.list(AuditEntry), key=lambda e: e.seq)[2:]:
        svc.repo.delete(AuditEntry, e.id)
    result = svc.verify_audit(check_data=False)
    assert not result["chain_errors"]
    # ... but the anchor reveals it
    assert any("removed" in e["error"] for e in result["anchor_errors"]) and not result["ok"]


def test_forged_anchor_is_rejected(svc, key):
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    forged = svc.repo.get(AuditAnchor, anchor.id)
    forged.statement = anchoring.statement(forged.seq, "0" * 64, forged.created_at)
    forged.head_hash = "0" * 64
    svc.repo.save(forged)
    errors = {e["error"] for e in svc.verify_audit()["anchor_errors"]}
    assert any("signature" in e for e in errors) and any("differs" in e for e in errors)


def test_resigned_anchor_with_another_key_is_caught_by_trusted_keys(svc, key, tmp_path, monkeypatch):
    """RM-SEC-003: whoever can write the database can store their own key next to their own signature."""
    made_as_before(svc, monkeypatch)   # what trusted_keys adds, also where the chain has no fingerprint
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    own = _fingerprint(key[0])

    other_path, _ = anchoring.generate_key(tmp_path / "attacker.pem")
    other = anchoring.load_private_key(str(other_path))
    forged = svc.repo.get(AuditAnchor, anchor.id)
    forged.public_key = anchoring.public_pem(other)
    forged.key_id = anchoring.key_id(forged.public_key)
    forged.signature = anchoring.sign(other, forged.statement)   # consistent in itself
    svc.repo.save(forged)

    # verified where the signing key is not configured: only the stored key could be used ...
    svc.anchor_key_path = None
    result = svc.verify_audit()
    assert result["ok"] and not result["anchors"][0]["verified"]
    assert any("trusted_keys" in w["warning"] for w in result["anchor_warnings"])
    # ... with the fingerprint kept outside the database, the forgery is found
    svc.trusted_keys = [own]
    result = svc.verify_audit()
    assert not result["ok"] and any("not a trusted key" in e["error"] for e in result["anchor_errors"])
    # and the genuine key passes
    genuine = svc.repo.get(AuditAnchor, anchor.id)
    genuine.public_key = anchoring.public_pem(anchoring.load_private_key(key[0]))
    genuine.key_id = anchoring.key_id(genuine.public_key)
    genuine.signature = anchoring.sign(anchoring.load_private_key(key[0]), genuine.statement)
    svc.repo.save(genuine)
    assert svc.verify_audit()["anchors"][0]["verified"]


def test_trusted_keys_must_be_full_fingerprints(key, tmp_path, monkeypatch):
    pem = anchoring.public_pem(anchoring.load_private_key(key[0]))
    fp = anchoring.key_fingerprint(pem)
    assert anchoring.key_trusted(pem, [fp.upper()])
    assert not anchoring.key_trusted(pem, [anchoring.key_id(pem)])   # 16 digits can be searched for
    config = tmp_path / "riskmesh.toml"
    config.write_text(f'[audit]\ntrusted_keys = ["{fp}"]\ntsa_ca_file = "ca.pem"\n', encoding="utf-8")
    settings = load_settings(str(config))
    assert settings.audit_trusted_keys == [fp]
    assert settings.audit_tsa_ca_file == str(tmp_path / "ca.pem")
    config.write_text(f'[audit]\ntrusted_keys = "{anchoring.key_id(pem)}"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="64 hex"):
        load_settings(str(config))
    monkeypatch.setenv("RISKMESH_AUDIT_TRUSTED_KEYS", f"{fp}, {'a' * 64}")
    config.write_text("", encoding="utf-8")
    assert load_settings(str(config)).audit_trusted_keys == [fp, "a" * 64]


# -- RFC 3161 time stamps -------------------------------------------------------------------

def test_time_stamp_from_authority(svc, tsa, monkeypatch, tmp_path):
    calls = []
    serve(monkeypatch, tsa, calls)
    svc.tsa_url = "https://tsa.example/tsr"
    svc.create_person("A")
    anchor = svc.create_anchor("quarter close")
    assert calls == ["https://tsa.example/tsr"] and anchor.tsa_time.startswith("2026-11-27")
    # signature checked, but nothing says this authority is the one we trust
    result = svc.verify_audit()
    assert result["ok"] and not result["anchors"][0]["verified"]
    assert any("tsa_ca_file" in w["warning"] for w in result["anchor_warnings"])
    # with the authority's CA configured, it is verified
    svc.tsa_ca_file = tsa.ca_file(tmp_path)
    result = svc.verify_audit()
    assert result["ok"] and result["anchors"][0]["verified"] and not result["anchor_warnings"]
    # a token for another hash
    stored = svc.repo.get(AuditAnchor, anchor.id)
    stored.tsa_token = base64.b64encode(tsa.token(b"\x00" * 32)).decode()
    svc.repo.save(stored)
    assert any("different hash" in e["error"] for e in svc.verify_audit()["anchor_errors"])


def test_unsigned_back_dated_time_stamp_is_refused(svc, tsa, monkeypatch, tmp_path):
    """RM-SEC-001: a token with the right hash but no signature passed - and could carry any date."""
    serve(monkeypatch, tsa)
    svc.tsa_url = "https://tsa.example/tsr"
    svc.create_person("A")
    anchor = svc.create_anchor()
    forged = svc.repo.get(AuditAnchor, anchor.id)
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    forged.tsa_token = base64.b64encode(unsigned_token(bytes.fromhex(forged.head_hash), when=old)).decode()
    forged.tsa_time = old.isoformat()
    svc.repo.save(forged)
    result = svc.verify_audit()
    assert not result["ok"] and any("not signed" in e["error"] for e in result["anchor_errors"])


def test_self_made_authority_is_refused_with_a_ca_file(svc, tsa, monkeypatch, tmp_path):
    """A forger can sign with a TSA certificate of their own; only the configured CA tells them apart."""
    made_as_before(svc, monkeypatch)
    serve(monkeypatch, tsa)
    svc.tsa_url = "https://tsa.example/tsr"
    svc.create_person("A")
    anchor = svc.create_anchor()
    forger = Authority("Forged TSA")
    forged = svc.repo.get(AuditAnchor, anchor.id)
    forged.tsa_token = base64.b64encode(forger.token(bytes.fromhex(forged.head_hash))).decode()
    svc.repo.save(forged)
    assert svc.verify_audit()["ok"]   # consistent in itself ...
    svc.tsa_ca_file = tsa.ca_file(tmp_path)
    result = svc.verify_audit()       # ... but not from the authority we trust
    assert not result["ok"] and any("not from a trusted" in e["error"] for e in result["anchor_errors"])


def test_stored_time_must_be_the_stamped_time(svc, tsa, monkeypatch, tmp_path):
    serve(monkeypatch, tsa)
    svc.tsa_url = "https://tsa.example/tsr"
    svc.tsa_ca_file = tsa.ca_file(tmp_path)
    svc.create_person("A")
    anchor = svc.create_anchor()
    forged = svc.repo.get(AuditAnchor, anchor.id)
    forged.tsa_time = "2020-01-01T00:00:00+00:00"
    svc.repo.save(forged)
    assert any("not the stamped time" in e["error"] for e in svc.verify_audit()["anchor_errors"])


@pytest.mark.parametrize("tamper, message", [
    ({"flip_signature": True}, "signature is not valid"),
    ({"attr_digest": b"\x00" * 32}, "does not cover its time-stamp info"),
    ({"cert_hash": b"\x00" * 32}, "another signing certificate"),
    ({"when": datetime(2025, 6, 1, tzinfo=timezone.utc)}, "not valid at the stamped time"),
])
def test_tampered_tokens(tsa, tamper, message):
    digest = b"\x02" * 32
    assert anchoring.verify_timestamp_token(tsa.token(digest), digest, trusted_cas=[tsa.ca])["trusted"]
    with pytest.raises(ValidationError, match=message):
        anchoring.verify_timestamp_token(tsa.token(digest, **tamper), digest, trusted_cas=[tsa.ca])


def test_rsa_authority():
    authority = Authority("RSA TSA", use_rsa=True)
    digest = b"" * 32
    assert anchoring.verify_timestamp_token(authority.token(digest), digest, trusted_cas=[authority.ca])["trusted"]
    with pytest.raises(ValidationError, match="signature is not valid"):
        anchoring.verify_timestamp_token(authority.token(digest, flip_signature=True), digest)


def test_verification_does_not_depend_on_the_caller_importing_tsp(tsa, tmp_path):
    """asn1crypto only knows the tst_info content type once asn1crypto.tsp is imported."""
    import subprocess
    import sys
    token = tmp_path / "token.der"
    token.write_bytes(tsa.token(b"" * 32))
    code = ("import sys; from riskmesh.domain import anchoring; "
            "print(anchoring.verify_timestamp_token(open(sys.argv[1], 'rb').read(), b'\x05' * 32)['time'])")
    out = subprocess.run([sys.executable, "-c", code, str(token)], capture_output=True, text=True, check=True)
    assert out.stdout.startswith("2026-11-27")


def test_certificate_must_be_for_time_stamping():
    plain = Authority("Not a TSA", eku=False)
    digest = b"\x03" * 32
    with pytest.raises(ValidationError, match="not one for time stamping"):
        anchoring.verify_timestamp_token(plain.token(digest), digest)


def test_create_anchor_refuses_an_untrusted_authority(svc, tsa, monkeypatch, tmp_path):
    serve(monkeypatch, Authority("Somebody else"))
    svc.tsa_url = "https://tsa.example/tsr"
    svc.tsa_ca_file = tsa.ca_file(tmp_path)
    svc.create_person("A")
    with pytest.raises(ValidationError, match="not from a trusted"):
        svc.create_anchor()
    assert not svc.list_anchors()
    serve(monkeypatch, None)   # an unsigned reply is refused even without a CA file
    svc.tsa_ca_file = None
    with pytest.raises(ValidationError, match="not signed"):
        svc.create_anchor()


def test_unreadable_ca_file_fails_the_verification(svc, tsa, monkeypatch, tmp_path):
    serve(monkeypatch, tsa)
    svc.tsa_url = "https://tsa.example/tsr"
    svc.create_person("A")
    svc.create_anchor()
    svc.tsa_ca_file = str(tmp_path / "missing.pem")
    result = svc.verify_audit()
    assert not result["ok"] and any("CA file" in e["error"] for e in result["anchor_errors"])


def test_refused_or_garbled_replies(tsa):
    digest = b"\x01" * 32
    status = tsp.PKIStatusInfo({"status": "rejection"}).dump()
    refused = b"0" + bytes([len(status)]) + status  # SEQUENCE { status } - a refusal carries no token
    with pytest.raises(ValidationError, match="refused"):
        anchoring.parse_timestamp_reply(refused, digest, 1)
    with pytest.raises(ValidationError):
        anchoring.parse_timestamp_reply(b"not asn1", digest, 1)
    ok = tsp.TimeStampResp({"status": {"status": "granted"},
                            "time_stamp_token": cms.ContentInfo.load(tsa.token(digest, 99))}).dump()
    with pytest.raises(ValidationError, match="nonce"):
        anchoring.parse_timestamp_reply(ok, digest, 1)
    assert anchoring.parse_timestamp_reply(ok, digest, 99)[1].startswith("2026-11-27")


def test_anchor_needs_configuration_and_entries(svc, key):
    with pytest.raises(ValidationError, match="not configured"):
        svc.create_anchor()
    svc.anchor_key_path = key[0]
    with pytest.raises(ValidationError, match="empty"):
        svc.create_anchor()


def test_key_file_is_private_and_not_overwritten(tmp_path):
    path, _ = anchoring.generate_key(tmp_path / "k.pem")
    with pytest.raises(FileExistsError):
        anchoring.generate_key(path)
    assert b"PRIVATE KEY" in path.read_bytes()


def test_overwriting_a_key_makes_a_new_private_file(tmp_path):
    path, first = anchoring.generate_key(tmp_path / "k.pem")
    if os.name == "posix":
        os.chmod(path, 0o644)                 # an old key left readable by others
    _, second = anchoring.generate_key(path, overwrite=True)
    assert second != first and b"PRIVATE KEY" in path.read_bytes()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["k.pem"]   # no temporary file left


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_key_is_never_written_through_a_symbolic_link(tmp_path, overwrite):
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep me", encoding="utf-8")
    link = tmp_path / "k.pem"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not let the tests make symbolic links")
    with pytest.raises(FileExistsError, match="symbolic link"):
        anchoring.generate_key(link, overwrite=overwrite)
    assert target.read_text(encoding="utf-8") == "keep me" and link.is_symlink()


# -- the signature algorithm --------------------------------------------------------------------

def test_new_anchors_record_and_sign_their_algorithm(svc, key):
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    assert anchor.signature_algorithm == "ed25519+ml-dsa-65"
    assert ('"signature_algorithm":"ed25519+ml-dsa-65"' in anchor.statement
            and '"riskmesh_audit_anchor":2' in anchor.statement)
    result = svc.verify_audit()
    assert result["ok"] and result["anchors"][0]["signature_algorithm"] == "ed25519+ml-dsa-65"
    assert "(ed25519+ml-dsa-65)" in anchoring.describe(anchor.to_dict())


def test_anchors_from_before_are_read_as_ed25519(svc, ed_key, monkeypatch):
    """An anchor stored before the field existed: version-1 statement, no algorithm, Ed25519 signature."""
    made_as_before(svc, monkeypatch)
    svc.create_person("A")
    head = svc.list_audit(limit=1)[0]
    private = anchoring.load_private_key(ed_key)
    old = AuditAnchor(seq=head.seq, head_hash=head.hash, statement="")
    old.created_at = old.updated_at = "2026-01-01T00:00:00+00:00"
    old.statement = anchoring.statement(old.seq, old.head_hash, old.created_at)
    assert '"riskmesh_audit_anchor":1' in old.statement and "signature_algorithm" not in old.statement
    old.public_key = anchoring.public_pem(private)
    old.key_id = anchoring.key_id(old.public_key)
    old.signature = anchoring.sign(private, old.statement)
    svc._store_anchor(old)
    result = svc.verify_audit()
    assert result["ok"] and result["anchors"][0]["signature_algorithm"] == "ed25519"


def test_the_algorithm_cannot_be_relabelled_or_removed(svc, key):
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()

    def errors_after(**change):
        stored = svc.repo.get(AuditAnchor, anchor.id)
        for name, value in change.items():
            setattr(stored, name, value)
        svc.repo.save(stored)
        found = {e["error"] for e in svc.verify_audit()["anchor_errors"]}
        svc.repo.save(svc.repo.get(AuditAnchor, anchor.id).__class__.from_dict(original))
        return found
    original = svc.repo.get(AuditAnchor, anchor.id).to_dict()

    # relabelled to look like an anchor from before: the signed statement still names the algorithm
    assert any("statement does not match" in e for e in errors_after(signature_algorithm=None))
    # an unknown algorithm is refused, not skipped
    assert any("does not know" in e for e in errors_after(signature_algorithm="ml-dsa-99"))
    # the signature removed while the statement still names an algorithm
    assert any("it was removed" in e for e in errors_after(signature=None, public_key=None, key_id=None))
    assert svc.verify_audit()["ok"]


def test_verify_signature_refuses_unknown_algorithms(key, ed_key):
    private = anchoring.load_private_key(ed_key)
    pem, sig = anchoring.public_pem(private), anchoring.sign(private, "text")
    assert anchoring.verify_signature(pem, "text", sig) and anchoring.verify_signature(pem, "text", sig, "ed25519")
    with pytest.raises(ValidationError, match="Unknown signature algorithm"):
        anchoring.verify_signature(pem, "text", sig, "rsa")
    hybrid = anchoring.load_private_key(key[0])
    pem, sig = anchoring.public_pem(hybrid), anchoring.sign(hybrid, "text")
    assert anchoring.verify_signature(pem, "text", sig, anchoring.HYBRID)
    assert not anchoring.verify_signature(pem, "text", sig, anchoring.ED25519)   # not read as Ed25519 alone


# -- a removed, emptied or altered anchor (report 4, RM-INT-002) ---------------------------------

def test_a_deleted_anchor_record_is_found(svc, key):
    svc.anchor_key_path = key[0]
    svc.trusted_keys = [_fingerprint(key[0])]
    svc.create_person("A")
    anchor = svc.create_anchor()
    svc.repo.delete(AuditAnchor, anchor.id)
    result = svc.verify_audit()
    assert not result["ok"] and any("record was deleted" in e["error"] for e in result["anchor_errors"])


def test_an_emptied_or_altered_anchor_is_found(svc, key):
    svc.anchor_key_path = key[0]
    svc.trusted_keys = [_fingerprint(key[0])]
    svc.create_person("A")
    anchor = svc.create_anchor()
    original = svc.repo.get(AuditAnchor, anchor.id).to_dict()

    def errors_after(**change):
        stored = AuditAnchor.from_dict(original)
        for name, value in change.items():
            setattr(stored, name, value)
        svc.repo.save(stored)
        found = anchor_errors(svc)
        svc.repo.save(AuditAnchor.from_dict(original))
        return found

    # every proof removed: the record is only a statement anyone can recompute
    emptied = errors_after(signature=None, public_key=None, key_id=None, signature_algorithm=None,
                           statement=anchoring.statement(anchor.seq, anchor.head_hash, anchor.created_at))
    assert any("changed after it was made" in e for e in emptied) and any("no proof" in e for e in emptied)
    assert any("changed after it was made" in e for e in errors_after(reason="something else"))
    assert any("key id" in e for e in errors_after(key_id="0" * 16))
    assert svc.verify_audit()["ok"] and svc.verify_audit()["anchors"][0]["verified"]


def test_anchors_from_before_are_held_to_their_entry_and_need_a_proof(svc, key, monkeypatch):
    """Their ANCHOR entries keep no fingerprint: what is left is the entry's seq/hash, a proof and the key id."""
    made_as_before(svc, monkeypatch)
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    assert svc.verify_audit()["ok"]
    stripped = svc.repo.get(AuditAnchor, anchor.id)
    stripped.signature = stripped.public_key = stripped.key_id = stripped.signature_algorithm = None
    stripped.statement = anchoring.statement(stripped.seq, stripped.head_hash, stripped.created_at)
    svc.repo.save(stripped)
    assert any("no proof" in e for e in anchor_errors(svc))

    svc.create_person("B")
    head = svc.list_audit(limit=1)[0]
    moved = svc.repo.get(AuditAnchor, anchor.id)
    moved.seq, moved.head_hash = head.seq, head.hash      # pointed at another entry
    svc.repo.save(moved)
    assert any("differs from what entry" in e for e in anchor_errors(svc))
    svc.repo.delete(AuditAnchor, anchor.id)
    assert any("record was deleted" in e for e in anchor_errors(svc))


def test_an_anchor_record_without_an_entry_is_found(svc, key):
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    made = svc.create_anchor()
    copy = AuditAnchor.from_dict({**made.to_dict(), "id": "planted"})
    svc.repo.save(copy)
    assert any("not in the audit log" in e for e in anchor_errors(svc))


def test_a_stripped_anchor_moved_to_another_entry_is_found(svc, key):
    """Stripped of its signature and re-pointed at the first entry, with a statement to match (from PR #9)."""
    svc.anchor_key_path = key[0]
    for name in ("A", "B", "C"):
        svc.create_person(name)
    anchor = svc.create_anchor()
    first = min(svc.repo.list(AuditEntry), key=lambda e: e.seq)
    stored = svc.repo.get(AuditAnchor, anchor.id)
    stored.signature = stored.public_key = stored.key_id = stored.signature_algorithm = None
    stored.seq, stored.head_hash = first.seq, first.hash
    stored.statement = anchoring.statement(first.seq, first.hash, stored.created_at)
    svc.repo.save(stored)
    errors = anchor_errors(svc)
    assert any("differs from what entry" in e for e in errors) and any("no proof" in e for e in errors)


def test_a_key_id_taken_away_is_found(svc, key, monkeypatch):
    made_as_before(svc, monkeypatch)   # no fingerprint in the entry: the key id check alone
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    stored = svc.repo.get(AuditAnchor, anchor.id)
    stored.key_id = None
    svc.repo.save(stored)
    assert any("key id" in e for e in anchor_errors(svc))


def test_removed_newest_entries_are_reported_once(svc, key):
    """The ANCHOR entry went with the newest entries: reported as removed entries, not also as 'not made by RiskMesh'."""
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    entries = {e.seq: e for e in svc.repo.list(AuditEntry)}
    result = svc.check_anchors({seq: e for seq, e in entries.items() if seq < anchor.seq})
    errors = [e["error"] for e in result["anchor_errors"]]
    assert any("is gone" in e for e in errors) and not any("not made by RiskMesh" in e for e in errors)


def test_an_altered_anchor_entry_does_not_break_verify(svc, key):
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    event = next(e for e in svc.repo.list(AuditEntry) if e.action == "ANCHOR" and e.entity_id == anchor.id)
    event.changes = {"anchored_seq": None, "anchored_hash": "not a list"}
    try:
        svc.repo.save(event)
    except Exception:   # SQL keeps the audit log append-only: the entry cannot be altered at all
        pytest.skip("this backend does not let an audit entry be altered")
    result = svc.verify_audit()
    assert not result["ok"] and any("differs from what entry" in e["error"] for e in result["anchor_errors"])


# -- hybrid signatures: Ed25519 and ML-DSA-65 ------------------------------------------------------

def test_keygen_makes_a_hybrid_key_with_one_fingerprint(key):
    private = anchoring.load_private_key(key[0])
    assert isinstance(private, anchoring.HybridKey) and anchoring.key_algorithm(private) == anchoring.HYBRID
    pem = anchoring.public_pem(private)
    assert pem.count("BEGIN PUBLIC KEY") == 2 and anchoring.key_id(pem) == key[1]
    text = Path(key[0]).read_text(encoding="ascii")
    assert text.count("BEGIN PRIVATE KEY") == 2


def test_both_halves_of_a_hybrid_signature_must_hold(key):
    private = anchoring.load_private_key(key[0])
    pem, sig = anchoring.public_pem(private), anchoring.sign(private, "text")
    ed_sig, pq_sig = sig.split(".")
    ed_pem = pem[:pem.index("-----END PUBLIC KEY-----") + len("-----END PUBLIC KEY-----\n")]
    other = anchoring.HybridKey.generate()
    other_ed, other_pq = anchoring.sign(other, "text").split(".")
    check = lambda p, s: anchoring.verify_signature(p, "text", s, anchoring.HYBRID)
    assert check(pem, sig)
    assert not check(pem, ed_sig)                        # the ML-DSA signature taken away
    assert not check(pem, pq_sig)                        # the Ed25519 signature taken away
    assert not check(pem, f"{ed_sig}.{other_pq}")        # ML-DSA half from another key
    assert not check(pem, f"{other_ed}.{pq_sig}")        # Ed25519 half from another key
    assert not check(pem, f"{pq_sig}.{ed_sig}")          # halves swapped
    assert not check(ed_pem, sig)                        # the ML-DSA key taken away
    assert not anchoring.verify_signature(pem, "other text", sig, anchoring.HYBRID)


def test_a_hybrid_anchor_with_a_stripped_half_fails(svc, key, monkeypatch):
    made_as_before(svc, monkeypatch)   # without the entry's fingerprint: the signature check alone
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    anchor = svc.create_anchor()
    stripped = svc.repo.get(AuditAnchor, anchor.id)
    stripped.signature = stripped.signature.split(".")[0]
    svc.repo.save(stripped)
    assert any("signature is not valid" in e for e in anchor_errors(svc))


def test_a_downgrade_to_ed25519_alone_is_refused(svc, key, monkeypatch):
    """Someone who can forge Ed25519 (e.g. with a quantum computer) re-signs an anchor with Ed25519 alone."""
    made_as_before(svc, monkeypatch)
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    svc.create_anchor()
    svc.create_person("B")
    second = svc.create_anchor()
    assert svc.verify_audit()["ok"]

    hybrid = anchoring.load_private_key(key[0])     # the forger has the Ed25519 half
    forged = svc.repo.get(AuditAnchor, second.id)
    forged.signature_algorithm = anchoring.ED25519
    forged.statement = anchoring.statement(forged.seq, forged.head_hash, forged.created_at, anchoring.ED25519)
    forged.public_key = anchoring.public_pem(hybrid.ed)
    forged.key_id = anchoring.key_id(forged.public_key)
    forged.signature = anchoring.sign(hybrid.ed, forged.statement)
    svc.repo.save(forged)
    svc.anchor_key_path = None                      # verified where only the anchors are at hand
    errors = anchor_errors(svc)
    assert any("a downgrade" in e for e in errors)
    svc.trusted_keys = [anchoring.key_fingerprint(anchoring.public_pem(hybrid))]
    assert any("not a trusted key" in e for e in anchor_errors(svc))


def test_old_ed25519_keys_and_anchors_still_work(svc, key, ed_key):
    """Ed25519 anchors made before still verify, and are never taken for hybrid ones; then the key changes."""
    svc.anchor_key_path = ed_key
    svc.create_person("A")
    old = svc.create_anchor()
    assert old.signature_algorithm == anchoring.ED25519 and "." not in old.signature
    svc.anchor_key_path = key[0]
    svc.create_person("B")
    new = svc.create_anchor()
    assert new.signature_algorithm == anchoring.HYBRID
    svc.anchor_key_path = None
    svc.trusted_keys = [anchoring.key_fingerprint(anchoring.public_pem(anchoring.load_private_key(p)))
                        for p in (ed_key, key[0])]
    result = svc.verify_audit()
    assert result["ok"] and [a["signature_algorithm"] for a in result["anchors"]] == ["ed25519", "ed25519+ml-dsa-65"]
    assert all(a["verified"] for a in result["anchors"])


def test_without_ml_dsa_hybrid_anchors_fail_instead_of_passing(svc, key, tmp_path, monkeypatch):
    svc.anchor_key_path = key[0]
    svc.create_person("A")
    svc.create_anchor()
    svc.anchor_key_path = None

    def missing():
        raise ValidationError("ML-DSA needs the Python package cryptography 48 or newer (test)")
    monkeypatch.setattr(core_anchoring, "_mldsa", missing)
    result = svc.verify_audit()
    assert not result["ok"] and any("cannot be checked" in e["error"] and "cryptography 48" in e["error"]
                                    for e in result["anchor_errors"])
    with pytest.raises(ValidationError, match="cryptography 48"):
        anchoring.generate_key(tmp_path / "new.pem")
    assert not (tmp_path / "new.pem").exists()
