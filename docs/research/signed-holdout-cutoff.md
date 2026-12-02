# Owner-signed Holdout cutoff

This release requires an external owner record before the protected Atlas historical and forward boundaries. The cutoff is still `1795392000000`. Verification compares the record with the exact clean Git checkout and uses an Ed25519 public key supplied by the owner. Verification uses OpenSSL from the protected runtime environment.

1. Choose your Ed25519 signing key and keep its private half with you. Install only the public key in SubjectPublicKeyInfo PEM format in an owner-controlled directory **outside the release checkout**, for example `E:\ATLAS-Authority\holdout\owner-public.pem`. Restrict writes to you or the provisioning administrator. The runtime identity needs read access only. Independently verify the key when provisioning it.
2. For the exact final release commit, create the signing message as UTF-8, with sorted JSON keys, no spaces, and no trailing newline. Replace `RELEASE_SHA` below with the 40-character lowercase commit ID.

   ```json
   {"payload":{"holdout_start_ms":1795392000000,"release_sha":"RELEASE_SHA","schema":"atlas.owner-holdout-cutoff.v1"},"role":"owner"}
   ```

   Sign those exact bytes with your Ed25519 key, for example using `openssl pkeyutl -sign -rawin -inkey owner-private.pem -in message.json -out signature.bin`. Base64-encode the 64 signature bytes and add them as the top-level `signature` string in the record alongside `payload` and `role`. Save the record outside the checkout.
3. In the owner-controlled runtime launcher or service configuration, set `ATLAS_HOLDOUT_OWNER_PUBLIC_KEY` and `ATLAS_HOLDOUT_OWNER_RECORD` to the absolute external file paths. Protect the launcher configuration, key directory, checkout and executable search path from the runtime operator. These settings must come from provisioning, never from a job, grant or receipt. Start only the separately approved clean release. Missing files, invalid signatures, a changed cutoff, or a release mismatch refuse the operation. Sign a new record for each approved release commit.

## Provisioned trust and release integrity

After the final merge, read the full commit ID from the approved release checkout and confirm it against the release you reviewed. Sign that ID. A draft SHA, parent SHA, or pre-merge tree identifier will fail on the final checkout.

Configure the protected launcher with absolute `ATLAS_HOLDOUT_GIT_EXE` and `ATLAS_HOLDOUT_OPENSSL_EXE` paths and their independently approved raw SHA-256 digests in `ATLAS_HOLDOUT_GIT_SHA256` and `ATLAS_HOLDOUT_OPENSSL_SHA256`. The verifier checks the files and their digests before use. Protect the launcher and its environment from the runtime operator. Restrict writes to the key, record, executables, their directories, Git metadata, interpreter, dynamic libraries, Python search path and dependency checkouts. Windows ACLs must be enforced by provisioning. POSIX checks ownership of the file and its immediate directory for root or the launcher identity. It rejects group or other writable path components except sticky directories. The provisioner must independently protect and trust the owners of higher-level directories. These checks cannot distinguish a legitimate owner from a provisioning administrator who can replace the launcher configuration.

Git status includes ignored and untracked paths. The separately verified dependency locations `.integration` and `tools/pit_oos_readiness/.native`, and the data-only `.pytest_cache`, are exceptions. Keep bytecode, generated outputs and any other untracked code outside the release tree. Exclude the cache and dependency directories from ordinary Python search paths. Protect the release against concurrent writes and prohibit Git index flags or configuration that hide tracked changes. The checkout check relies on pinned Git and its protected metadata. Signature caching keys off the exact record, public key, release and OpenSSL pin. The tree, file and tool checks still run on each call.
