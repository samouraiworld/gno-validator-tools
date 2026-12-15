# gnokms-import-key

Imports an existing validator consensus key into a gnokey keybase, so
[gnokms](https://github.com/gnolang/gno/tree/master/contribs/gnokms) can sign
with it. The validator keeps its key and its address: no on-chain change.

gno ships no tool for this: `gnokey add --recover` derives a new secp256k1 key
from a mnemonic, and `gnokey import` only reads an armored key.

Sources (one of):

- `-tmkms-key consensus.key`: a tmkms softsign key (base64 of the 32-byte
  ed25519 seed), as `roles/tmkms` and `devnet/bootstrap.sh` write it;
- `-priv-validator-key priv_validator_key.json`: a gnoland key file, any key
  type the pinned gno version knows.

```bash
# Build against the gno version the node runs (go.mod pins v1.8.1).
go build -o gnokms-import-key .

# Check first: prints the address and public key, writes nothing.
./gnokms-import-key -tmkms-key consensus.key -dry-run

# Import. -expect-address refuses a key with another address.
./gnokms-import-key -tmkms-key consensus.key \
  -expect-address <g1 validator address> -home /path/to/keybase
```

The password is asked twice on the terminal, or read from the first line of
stdin with `-password-stdin`. It refuses to overwrite a key with the same name.

Then run `gnokms gnokey validator -home /path/to/keybase ...`. The full switch,
with the sign-state carry and the limits of gnokms (it keeps no double-sign
state of its own), is in
[`TMKMS.md` §11](../../TMKMS.md#11-switching-to-gnokms-same-key).

Tests: `go test ./...`.
