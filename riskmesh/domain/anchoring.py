"""
Anchoring the audit chain: proof from outside the chain.

The hash chain reveals altered, inserted or removed entries - except the
newest ones: delete the last entries and the chain still looks fine. An
anchor fixes "entry #seq had hash H" in two independent ways:

1. Signature (hybrid: Ed25519 and ML-DSA-65, both must hold; keys made before
   are Ed25519 alone). `riskmesh audit keygen` creates a key pair; the private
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

from typing import Optional

from coremesh import anchoring as _core
from coremesh.anchoring import (
    ED25519,
    HYBRID,
    LEGACY_ALGORITHM,
    PQ_ALGORITHM,
    PQ_CONTEXT,
    SIGNATURE_ALGORITHMS,
    STATEMENT_VERSION,
    HybridKey,
    describe,
    generate_key,
    key_algorithm,
    key_fingerprint,
    key_id,
    key_trusted,
    load_ca_bundle,
    parse_timestamp_reply,
    parse_timestamp_token,
    pq_available,
    public_pem,
    request_timestamp,
    sign,
    statement,
    timestamp_request,
    verify_signature,
    verify_timestamp_token,
)


def load_private_key(path: str, usage: Optional[str] = None):
    """The signing key in `path`: Ed25519 alone (a key made before), or a hybrid key."""
    return _core.load_private_key(path, usage or "create one with `riskmesh audit keygen`")


__all__ = ["ED25519", "HYBRID", "LEGACY_ALGORITHM", "PQ_ALGORITHM", "PQ_CONTEXT", "SIGNATURE_ALGORITHMS",
           "STATEMENT_VERSION", "HybridKey", "describe", "generate_key", "key_algorithm", "key_fingerprint", "key_id",
           "key_trusted", "load_ca_bundle", "load_private_key", "parse_timestamp_reply", "parse_timestamp_token",
           "pq_available", "public_pem", "request_timestamp", "sign", "statement", "timestamp_request",
           "verify_signature", "verify_timestamp_token"]
