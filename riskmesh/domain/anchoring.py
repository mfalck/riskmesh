"""
Anchoring the audit chain: proof from outside the chain.

The hash chain reveals altered, inserted or removed entries - except the
newest ones: delete the last entries and the chain still looks fine. An
anchor fixes "entry #seq had hash H" in two independent ways:

1. Signature (Ed25519). `riskmesh audit keygen` creates a key pair; the private
   key signs a small statement about the chain head. Keep the private key away
   from the database (and note the public-key fingerprint somewhere else);
   otherwise someone with full server access could re-sign a shortened chain.

2. RFC 3161 time stamp. The chain-head hash is sent to a time-stamp authority
   (e.g. https://freetsa.org/tsr or a qualified Danish/EU TSA), which signs
   "this hash existed at time T". This needs no secret on the server and
   cannot be back-dated, so it is the stronger proof. Only the hash leaves the
   server - no data. `verify` checks the authority's signature, and with
   [audit] tsa_ca_file also that the certificate leads to the authority's CA.
   Independent check: openssl ts -verify -digest <head_hash> -in anchor.tsr -CAfile tsa-ca.pem

Trust lives outside the database: [audit] trusted_keys (fingerprints of the
signing keys) and [audit] tsa_ca_file. Without them, `verify` can only say that
an anchor is consistent with the key and certificate stored in the anchor
itself - which someone with write access to the database could replace - and it
reports that as a warning.

Both are optional; an anchor needs at least one of them.
"""

import base64
import hashlib
import json
import os
import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .errors import ValidationError

STATEMENT_VERSION = 2   # 1: anchors made before they recorded their signature algorithm

# Signature algorithms an anchor may name. An anchor records its algorithm, and the algorithm is part of
# what is signed, so a later algorithm (e.g. a post-quantum one) can be added without old anchors changing
# meaning, and an anchor cannot be relabelled without its signature failing. Anything else is refused.
ED25519 = "ed25519"
SIGNATURE_ALGORITHMS = (ED25519,)
LEGACY_ALGORITHM = ED25519   # what an anchor without the field was signed with


# -- statements -------------------------------------------------------------------

def statement(seq: int, head_hash: str, created_at: str, algorithm: Optional[str] = None) -> str:
    """
    The exact bytes that are signed (canonical JSON). With `algorithm`, the version-2 statement that
    names it; without, the version-1 statement of anchors made before (and of anchors with no signature).
    """
    content: Dict[str, Any] = {"riskmesh_audit_anchor": 1, "seq": seq, "head_hash": head_hash,
                               "created_at": created_at}
    if algorithm is not None:
        content.update(riskmesh_audit_anchor=STATEMENT_VERSION, signature_algorithm=algorithm)
    return json.dumps(content, sort_keys=True, separators=(",", ":"))


# -- Ed25519 keys and signatures -----------------------------------------------------

def generate_key(path: Path, overwrite: bool = False) -> Tuple[Path, str]:
    """Writes a new private key (PEM) readable only by the owner; returns (path, key id)."""
    import tempfile

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    path = Path(path)
    if path.is_symlink():
        raise FileExistsError(f"{path} is a symbolic link; RiskMesh does not write a key through it")
    if os.path.lexists(path) and not overwrite:
        raise FileExistsError(f"{path} already exists")
    if path.is_dir():
        raise IsADirectoryError(f"{path} is a folder")
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # a new 0o600 file in the same folder that then takes the name in one step: an old file's
    # permissive mode is never kept, and a link at the path is replaced, never written through
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.chmod(tmp, 0o600)
            f.write(pem)
            f.flush()
            os.fsync(f.fileno())
        if overwrite:
            if path.is_symlink():   # checked again just before the name changes
                raise FileExistsError(f"{path} is a symbolic link; RiskMesh does not write a key through it")
            os.replace(tmp, path)
        else:
            try:
                os.link(tmp, path)  # fails if anything has taken the name meanwhile
            except FileExistsError:
                raise FileExistsError(f"{path} already exists") from None
            except OSError:         # no hard links here (e.g. FAT): checked once more, then renamed
                if os.path.lexists(path):
                    raise FileExistsError(f"{path} already exists") from None
                os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)
    return path, key_id(public_pem(key))


def load_private_key(path: str):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    try:
        key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    except (OSError, ValueError) as e:
        raise ValidationError(f"Cannot read the audit signing key {path}: {e}") from e
    if not isinstance(key, Ed25519PrivateKey):
        raise ValidationError("The audit signing key must be an Ed25519 key (create one with `riskmesh audit keygen`).")
    return key


def public_pem(private_key) -> str:
    from cryptography.hazmat.primitives import serialization
    return private_key.public_key().public_bytes(serialization.Encoding.PEM,
                                                 serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def key_fingerprint(public_key_pem: str) -> str:
    """SHA-256 of the public key's PEM: what [audit] trusted_keys should hold."""
    return hashlib.sha256(public_key_pem.encode()).hexdigest()


def key_id(public_key_pem: str) -> str:
    """The short form (first 16 hex digits of the fingerprint) shown in lists."""
    return key_fingerprint(public_key_pem)[:16]


def key_trusted(public_key_pem: str, trusted: List[str]) -> bool:
    """Whether the key's full fingerprint is in `trusted`. The 16-digit key id is not enough: a key
    with the same first 16 digits can be searched for."""
    fp = key_fingerprint(public_key_pem)
    return fp in {t.strip().lower() for t in trusted}


def sign(private_key, text: str) -> str:
    return base64.b64encode(private_key.sign(text.encode())).decode()


def verify_signature(public_key_pem: str, text: str, signature_b64: str, algorithm: str = ED25519) -> bool:
    """Whether `signature_b64` is `algorithm`'s signature of `text`; an unknown algorithm is refused."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if algorithm not in SIGNATURE_ALGORITHMS:
        raise ValidationError(f"Unknown signature algorithm {algorithm!r}: this RiskMesh knows "
                              f"{', '.join(SIGNATURE_ALGORITHMS)}.")
    try:
        key = serialization.load_pem_public_key(public_key_pem.encode())
        if not isinstance(key, Ed25519PublicKey):  # anchors are signed with Ed25519 only
            return False
        key.verify(base64.b64decode(signature_b64), text.encode())
        return True
    except (InvalidSignature, ValueError):
        return False


# -- RFC 3161 time stamps ---------------------------------------------------------------

def timestamp_request(digest: bytes, nonce: int) -> bytes:
    from asn1crypto import algos, tsp
    return tsp.TimeStampReq({
        "version": 1,
        "message_imprint": tsp.MessageImprint({
            "hash_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
            "hashed_message": digest,
        }),
        "nonce": nonce,
        "cert_req": True,
    }).dump()


TIME_STAMPING = "1.3.6.1.5.5.7.3.8"   # id-kp-timeStamping
_HASHES = ("sha256", "sha384", "sha512")
MAX_CHAIN = 8


def load_ca_bundle(path: str) -> List[Any]:
    """The certificates (PEM, one or more) of the time-stamp authorities we trust."""
    from cryptography import x509
    try:
        certs = x509.load_pem_x509_certificates(Path(path).read_bytes())
    except (OSError, ValueError) as e:
        raise ValidationError(f"Cannot read the time-stamp CA file {path}: {e}") from e
    if not certs:
        raise ValidationError(f"The time-stamp CA file {path} holds no certificates.")
    return certs


def verify_timestamp_token(token_der: bytes, digest: bytes, nonce: Optional[int] = None,
                           trusted_cas: Optional[List[Any]] = None) -> Dict[str, Any]:
    """
    Verifies an RFC 3161 time-stamp token for `digest` and returns {"time", "signer", "trusted"}.

    Always: the token covers `digest` (and `nonce`), it has exactly one signer, the signed attributes
    hold the content type and the digest of the time-stamp info, the ESS signing-certificate
    attribute names the signer's certificate, that certificate may sign time stamps and was valid at
    the stamped time, and its signature over the signed attributes holds.
    With trusted_cas: the signer's certificate also leads, through certificates that were valid at
    that time, to one of them ("trusted"). Without, anyone can make a token that passes - the result
    says so. Revocation (CRL/OCSP) is not checked.
    """
    from asn1crypto import cms, tsp  # noqa: F401 - importing tsp is what teaches cms the tst_info type
    try:
        signed = cms.ContentInfo.load(token_der)["content"]
        eci = signed["encap_content_info"]
        if eci["content_type"].native != "tst_info":
            raise ValueError("it does not hold time-stamp info")
        econtent = eci["content"].contents
        info = eci["content"].parsed
        when = info["gen_time"].native
        hashed = info["message_imprint"]["hashed_message"].native
        signers = list(signed["signer_infos"])
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise ValidationError(f"Not a valid time-stamp token: {e}") from e
    if hashed != digest:
        raise ValidationError("The time stamp covers a different hash.")
    if nonce is not None and info["nonce"].native != nonce:
        raise ValidationError("The time-stamp reply does not answer our request (nonce).")
    if len(signers) != 1:
        raise ValidationError(f"The time stamp is not signed (it has {len(signers)} signers, not 1).")
    si = signers[0]
    hash_name = si["digest_algorithm"]["algorithm"].native
    if hash_name not in _HASHES:
        raise ValidationError(f"The time stamp uses the digest {hash_name}, which is not accepted.")

    attrs = {a["type"].native: a["values"] for a in (si["signed_attrs"] or [])}
    if not attrs:
        raise ValidationError("The time stamp's signature covers no signed attributes.")
    if "content_type" not in attrs or attrs["content_type"][0].native != "tst_info":
        raise ValidationError("The time stamp's signed content type is not time-stamp info.")
    if "message_digest" not in attrs or attrs["message_digest"][0].native != hashlib.new(hash_name, econtent).digest():
        raise ValidationError("The time stamp's signature does not cover its time-stamp info.")

    embedded = [c.chosen.dump() for c in (signed["certificates"] or []) if c.name == "certificate"]
    pool = [_cert(d) for d in embedded] + list(trusted_cas or [])
    signer = _signer_certificate(si, pool)
    _check_ess(attrs, signer)
    _check_tsa_certificate(signer, when)
    signed_bytes = b"\x31" + si["signed_attrs"].dump()[1:]   # the attributes are signed as a SET OF
    _check_signature(signer, si, hash_name, signed_bytes)
    if trusted_cas:
        _check_chain(signer, pool, trusted_cas, when)
    return {"time": when.isoformat(), "signer": signer.subject.rfc4514_string(), "trusted": bool(trusted_cas)}


def parse_timestamp_token(token_der: bytes, digest: bytes, nonce: Optional[int] = None,
                          trusted_cas: Optional[List[Any]] = None) -> str:
    """verify_timestamp_token(), returning only the authority's time (ISO)."""
    return verify_timestamp_token(token_der, digest, nonce, trusted_cas)["time"]


def _cert(der: bytes):
    from cryptography import x509
    return x509.load_der_x509_certificate(der)


def _signer_certificate(si, pool):
    from asn1crypto import x509 as ax
    from cryptography import x509
    sid = si["sid"]
    for c in pool:
        if sid.name == "issuer_and_serial_number":
            if ax.Name.load(c.issuer.public_bytes()) == sid.chosen["issuer"] and                     c.serial_number == sid.chosen["serial_number"].native:
                return c
        else:
            try:
                ski = c.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
            except x509.ExtensionNotFound:
                ski = x509.SubjectKeyIdentifier.from_public_key(c.public_key()).digest
            if ski == sid.chosen.native:
                return c
    raise ValidationError("The time stamp's signing certificate is not in the token or the trusted CA file.")


def _check_ess(attrs, signer) -> None:
    """RFC 3161/5816: the signed attributes must name the signer's certificate by its hash."""
    from cryptography.hazmat.primitives import serialization
    der = signer.public_bytes(serialization.Encoding.DER)
    if "signing_certificate_v2" in attrs:
        first = attrs["signing_certificate_v2"][0]["certs"][0]
        algo = first["hash_algorithm"]["algorithm"].native if first["hash_algorithm"] else "sha256"
        if algo not in _HASHES or first["cert_hash"].native != hashlib.new(algo, der).digest():
            raise ValidationError("The time stamp's signed attributes name another signing certificate.")
    elif "signing_certificate" in attrs:
        if attrs["signing_certificate"][0]["certs"][0]["cert_hash"].native != hashlib.sha1(der).digest():
            raise ValidationError("The time stamp's signed attributes name another signing certificate.")
    else:
        raise ValidationError("The time stamp does not name its signing certificate (ESS attribute missing).")


def _valid_at(cert, when) -> bool:
    return cert.not_valid_before_utc <= when <= cert.not_valid_after_utc


def _check_tsa_certificate(cert, when) -> None:
    from cryptography import x509
    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        eku = []
    if TIME_STAMPING not in {u.dotted_string for u in eku}:
        raise ValidationError("The time stamp's signing certificate is not one for time stamping.")
    if not _valid_at(cert, when):
        raise ValidationError("The time stamp's signing certificate was not valid at the stamped time.")


def _check_signature(cert, si, hash_name: str, data: bytes) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
    def make(name: str) -> "hashes.HashAlgorithm":
        return {"sha256": hashes.SHA256(), "sha384": hashes.SHA384(), "sha512": hashes.SHA512()}[name]
    h = make(hash_name)
    key, sig = cert.public_key(), si["signature"].native
    algo = si["signature_algorithm"].signature_algo
    try:
        if isinstance(key, rsa.RSAPublicKey) and algo == "rsassa_pss":
            params = si["signature_algorithm"]["parameters"]
            pss_hash = make(params["hash_algorithm"]["algorithm"].native)
            key.verify(sig, data, padding.PSS(padding.MGF1(pss_hash), params["salt_length"].native), pss_hash)
        elif isinstance(key, rsa.RSAPublicKey) and algo == "rsassa_pkcs1v15":
            key.verify(sig, data, padding.PKCS1v15(), h)
        elif isinstance(key, ec.EllipticCurvePublicKey) and algo == "ecdsa":
            key.verify(sig, data, ec.ECDSA(h))
        elif isinstance(key, ed25519.Ed25519PublicKey) and algo == "ed25519":
            key.verify(sig, data)
        else:
            raise ValidationError(f"The time stamp's signature algorithm {algo} is not supported.")
    except (InvalidSignature, KeyError, ValueError) as e:
        raise ValidationError("The time stamp's signature is not valid.") from e


def _check_chain(signer, pool, trusted, when) -> None:
    """A path from the signer to a trusted certificate; every certificate valid at `when`."""
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    anchors = {c.fingerprint(hashes.SHA256()) for c in trusted}
    current = signer
    for _ in range(MAX_CHAIN):
        if current.fingerprint(hashes.SHA256()) in anchors:
            return
        issuer = None
        for cand in pool:
            if cand.subject != current.issuer or cand is current:
                continue
            try:
                ca = cand.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            except x509.ExtensionNotFound:
                ca = False
            if not ca or not _valid_at(cand, when):
                continue
            try:
                current.verify_directly_issued_by(cand)
            except (InvalidSignature, ValueError, TypeError):  # not its issuer, or an unsupported key
                continue
            issuer = cand
            break
        if issuer is None:
            break
        current = issuer
    raise ValidationError("The time stamp is not from a trusted time-stamp authority "
                          "(its certificate does not lead to one in the CA file).")


def parse_timestamp_reply(body: bytes, digest: bytes, nonce: int,
                          trusted_cas: Optional[List[Any]] = None) -> Tuple[bytes, str]:
    # Parsed field by field: a refusal has no token, which asn1crypto's TimeStampResp
    # does not allow although RFC 3161 does.
    from asn1crypto import core, tsp
    try:
        outer = core.Sequence.load(body)
        status_info = tsp.PKIStatusInfo.load(outer[0].dump())
        status = status_info["status"].native
    except (ValueError, TypeError, KeyError, IndexError) as e:
        raise ValidationError(f"The time-stamp authority sent an invalid reply: {e}") from e
    if status not in ("granted", "granted_with_mods"):
        text = " ".join(status_info["status_string"].native or []) if status_info["status_string"] else ""
        raise ValidationError(f"The time-stamp authority refused: {status} {text}".strip())
    try:
        token = outer[1].dump()
    except (ValueError, IndexError) as e:
        raise ValidationError("The time-stamp reply has no token.") from e
    return token, parse_timestamp_token(token, digest, nonce, trusted_cas)


def request_timestamp(tsa_url: str, digest: bytes, timeout: float = 15,
                      trusted_cas: Optional[List[Any]] = None) -> Tuple[bytes, str]:
    """Asks the authority to time-stamp `digest` (only the hash is sent) and verifies the reply
    (see verify_timestamp_token). Returns (token DER, time)."""
    import httpx
    nonce = secrets.randbits(63)
    try:
        r = httpx.post(tsa_url, content=timestamp_request(digest, nonce), timeout=timeout,
                       headers={"Content-Type": "application/timestamp-query"})
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise ValidationError(f"Could not reach the time-stamp authority {tsa_url}: {e}") from e
    return parse_timestamp_reply(r.content, digest, nonce, trusted_cas)


def describe(anchor: Dict[str, Any]) -> str:
    parts = [f"#{anchor['seq']} {anchor['head_hash'][:16]}…"]
    if anchor.get("key_id"):
        parts.append(f"signed ({anchor.get('signature_algorithm') or LEGACY_ALGORITHM}) by key {anchor['key_id']}")
    if anchor.get("tsa_time"):
        parts.append(f"time-stamped {anchor['tsa_time'][:19]} by {anchor.get('tsa_url')}")
    return ", ".join(parts)
