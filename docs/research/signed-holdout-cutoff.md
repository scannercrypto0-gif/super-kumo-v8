# Owner-signed Holdout cutoff

This release requires an external owner record before the protected Atlas historical and forward boundaries. The cutoff is still `1795392000000`. Verification compares the record with the exact clean Git checkout and uses an Ed25519 public key supplied by the owner. Verification uses OpenSSL from the protected runtime environment.

1. Choose your Ed25519 signing key and keep its private half with you. Install only the public key in SubjectPublicKeyInfo PEM format in an owner-controlled directory **outside the release checkout**, for example `E:\ATLAS-Authority\holdout\owner-public.pem`. Restrict writes to you or the provisioning administrator. The runtime identity needs read access only. Independently verify the key when provisioning it.
2. For the exact final release commit, create the signing message as UTF-8, with sorted JSON keys, no spaces, and no trailing newline. Replace `RELEASE_SHA` below with the 40-character lowercase commit ID.

   ```json
   {"payload":{"holdout_start_ms":1795392000000,"release_sha":"RELEASE_SHA","schema":"atlas.owner-holdout-cutoff.v1"},"role":"owner"}
   ```

   Sign those exact bytes with your Ed25519 key, for example using `openssl pkeyutl -sign -rawin -inkey owner-private.pem -in message.json -out signature.bin`. Base64-encode the 64 signature bytes and add them as the top-level `signature` string in the record alongside `payload` and `role`. Save the record outside the checkout.
3. In the owner-controlled runtime launcher or service configuration, set `ATLAS_HOLDOUT_OWNER_PUBLIC_KEY` and `ATLAS_HOLDOUT_OWNER_RECORD` to the absolute external file paths. Protect the launcher configuration, key directory, checkout and executable search path from the runtime operator. These settings must come from provisioning, never from a job, grant or receipt. Start only the separately approved clean release. Missing files, invalid signatures, a changed cutoff, or a release mismatch refuse the operation. Sign a new record for each approved release commit.
