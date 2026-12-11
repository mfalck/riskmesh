# Encryption of stored data - design draft

Status: **draft.** Only the hybrid post-quantum signing of audit anchors (section 4) is built. Open
decisions are in section 9.

Today anyone who can open the data file (JSON), the database (SQLite, a sandbox, PostgreSQL, Neo4j) or a
backup can read every risk, amount and finding in it. Full-disk encryption (BitLocker, FileVault, LUKS)
only helps when a disk is stolen: not when the folder is shared, synchronised (OneDrive, SharePoint),
backed up elsewhere or copied. This design lets RiskMesh encrypt what it stores itself, either all of a
workspace or chosen records and fields, with a key RiskMesh makes or one the user brings.

## 1. What it protects, and what it does not

| Protects against | Does not protect against |
|---|---|
| Someone who gets the data file, a database dump, a backup or a sandbox file without the key | Anyone who can use RiskMesh with a role that sees the data: decryption happens in RiskMesh |
| A database administrator or a backup operator reading the content | Someone who has the key, or the operating-system account the key is bound to |
| Records copied between workspaces or swapped inside a file (section 4) | A compromised RiskMesh process: keys and plaintext are in its memory |
| Synchronised and shared folders | What leaves RiskMesh unencrypted on purpose: exports, reports, workbooks (section 6) |

Encryption is not access control. Who may see what is still decided by roles and workspaces. A record
encrypted with a key of its own (section 3) adds protection outside RiskMesh, not inside it.

## 2. Two levels: the whole workspace, and chosen records

Both use the same keys and the same format (section 4), and can be combined.

- **Whole workspace (storage level).** Everything the workspace stores is encrypted: data, the audit
  log's details, runs, the raw archive of imported files, sandboxes and backups.
  - SQLite and sandboxes: an encrypted SQLite (SQLCipher), so the file cannot be read at all.
  - JSON: the whole file as one encrypted envelope.
  - PostgreSQL and Neo4j: the server's own encryption at rest is the operator's job, and RiskMesh
    does not imitate it. Record-level encryption (below) is what RiskMesh offers on those backends.
- **Chosen records and fields (record level).** Sensitive content is encrypted field by field, before
  it reaches the storage, on every backend:
  - **By field:** e.g. risk names and descriptions, loss estimates, findings, incident details,
    supplier and customer data, people. The configuration names the fields per entity type.
  - **By record:** a record marked confidential (e.g. a risk about a named person, an incident under
    investigation, an acquisition target) has its sensitive fields encrypted with a key of its own
    group (section 3), whatever the general setting.
  - **Never encrypted:** ids, references between records, entity type, timestamps and status fields
    that storage and queries need. Which of these still say too much (e.g. a risk's unit) is listed
    per entity type, so the choice is visible.

**What record level costs:**
- The database cannot search, sort or filter on encrypted fields. RiskMesh does it after decrypting,
  which is fine for the sizes RiskMesh handles but must be measured on the large demo set.
- The SQL views for Power BI show encrypted fields as unreadable. Either a view decrypts (and the
  reporting tool then sees plaintext) or the field is left out. This is chosen per view.
- Neo4j's graph queries cannot use encrypted properties.

## 3. Keys

**Envelope encryption.** Data is encrypted with data keys (DEK). Each data key is stored wrapped
(encrypted) by a key-encryption key (KEK). Only the KEK has to be protected outside RiskMesh.

- **One data key per workspace**, one per sandbox, and one per *key group* for records with keys of
  their own. A sandbox never uses its workspace's data key, so deleting a sandbox's key deletes its
  data for good (crypto-shredding), also in backups.
- **Rotation:** a new KEK rewraps the data keys without touching the data. A new data key re-encrypts
  in the background, record by record, and the old one is kept until nothing uses it.

**Where the KEK comes from: a built-in key, or the user's own.**

| Source | For | Notes |
|---|---|---|
| **Built-in, bound to the Windows user (DPAPI)** or the OS keyring on macOS/Linux | One person on one machine | Nothing to type. Only that account on that machine can open the data, so a recovery key (below) is required. |
| **Built-in, from a passphrase** (Argon2id) | Data moved between machines | Asked for at start. A forgotten passphrase without a recovery key means the data is lost. |
| **Imported own key (BYOK):** a 256-bit key file the user made | Organisations that keep keys themselves | RiskMesh reads it from a path or environment variable, never stores it in the workspace, and records only its fingerprint. |
| **Own key in a key service:** Azure Key Vault, AWS KMS, HashiCorp Vault, later PKCS#11/HSM | Servers | The KEK never leaves the service; RiskMesh asks it to wrap and unwrap data keys. One adapter per service. |

- **Recovery key.** When encryption is switched on, RiskMesh shows a recovery key once (and can print
  it), which also unwraps the data keys. It is not stored anywhere by RiskMesh.
- **Switching source** (e.g. from the built-in key to an imported one) rewraps the data keys; the data
  is not re-encrypted.
- **The key is never in the data, the configuration file, logs, exports or error messages.** The
  configuration names where the key is, not the key.

## 4. Format and algorithms

- **AES-256-GCM** for data and for wrapping data keys. Each encrypted value is an envelope with a
  format version, the algorithm, the data key's id, a random nonce and the ciphertext, so algorithms
  and keys can change without breaking old data.
- **Bound to its place.** The associated data of each value is workspace, entity type, record id and
  field name. A value copied to another record, field or workspace does not decrypt, so it is refused
  rather than shown in the wrong place.
- **Keys from passphrases** with Argon2id (scrypt where Argon2 is not available), parameters stored
  with the wrapped key.
- **Post-quantum (PQC), from the start.**
  - Encryption at rest is symmetric (AES-256-GCM, keys from Argon2id), which keeps adequate strength
    against quantum computers. It needs no post-quantum algorithm.
  - No RSA or elliptic-curve key wrapping or key exchange is used anywhere in this design. Where a
    public-key step is needed (a backup encrypted to another party, a key service that wraps with a
    public key), it is hybrid: X25519 together with ML-KEM-768 (FIPS 203), so it holds if either holds.
  - Audit anchors are signed hybrid: Ed25519 and ML-DSA-65 (FIPS 204), both required to verify, with
    the algorithm recorded on each anchor. Anchors made before keep verifying as Ed25519 only.
    **Built** (`riskmesh/domain/anchoring.py`).
  - The `cryptography` package provides ML-KEM and ML-DSA (`cryptography>=48`, with OpenSSL 3.5 or
    later), so no new dependency is needed.
  - TLS in transit is the reverse proxy's job; it should offer hybrid key exchange
    (X25519MLKEM768). RFC 3161 time stamps use the time-stamp authority's algorithms.

## 5. The audit trail and integrity

- **Details are encrypted.** An audit entry's details hold the values that changed, so they are
  encrypted like the data. Actions, entity types, ids, users and times stay readable, so the history
  can be read and checked without the key.
- **The chain stays verifiable without the key.** An entry's hash is taken over what is stored (the
  ciphertext), so an auditor can verify the chain and anchors without being able to read the data.
- **`state_hash` becomes keyed.** A plain SHA-256 of a record lets someone confirm a guess (e.g. an
  amount). With encryption it is an HMAC with a key derived from the data key.
- Changing encryption (on, off, rotation, a new key source) is an audited action with its own entry.

## 6. What leaves RiskMesh

- **Backups** are encrypted with the workspace's data key, or with a separate backup key, so a backup
  can be restored on another machine without the original's operating-system account.
- **Exports, reports and workbooks** are plaintext by nature. The person exporting is told so; a
  workspace can require a reason (recorded in the audit trail) or forbid exporting encrypted fields.
- **The raw archive** of imported files (scans, findings, workbooks) is encrypted like the data.
- **Logs and error messages** never contain decrypted field values.

## 7. Turning it on for existing data

- `riskmesh encryption enable` encrypts a workspace in place: it takes a backup first, encrypts in
  one transaction (or file replace for JSON), verifies the audit chain afterwards and shows the
  recovery key. `disable` is the reverse and needs an administrator and a reason.
- A workspace without encryption keeps working as today. Encrypted and unencrypted workspaces can
  live side by side.

## 8. Order of work

1. Format, keys and key sources (built-in DPAPI/keyring and passphrase, imported key file), recovery
   key, and the threat model in SECURITY.md.
2. Whole-workspace encryption for JSON, SQLite and sandboxes, and encrypted backups.
3. Record level: chosen fields per entity type on every backend, and confidential records with key
   groups. The audit details and keyed `state_hash`.
4. Key services (Azure Key Vault first), rotation and switching source.
5. The clients: status, enable/disable and recovery in the web and desktop apps, and the Power BI
   views.

## 9. Open decisions

1. Which fields are encrypted by default at record level, and which reference fields count as
   revealing too much to stay readable.
2. Whether key groups are only for protection outside RiskMesh, or later also tied to roles (a group
   only some users' sessions can unwrap). The second is real access control and a much larger change.
3. Which key service first, and whether PKCS#11/HSM is needed for version 2.
4. Whether a workspace may forbid exports of encrypted fields altogether.
5. SQLCipher adds a compiled dependency (as `riskmesh[encryption]`). Acceptable, or JSON-style
   envelope encryption for SQLite too?
6. Whether the recovery key can be split between several people (e.g. two of three).
7. ML-DSA-65 (NIST level 3) or ML-DSA-87 (level 5) for anchors, and ML-KEM-768 or ML-KEM-1024, in
   line with the Danish public-sector advice the user follows.
