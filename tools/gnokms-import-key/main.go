// Command gnokms-import-key imports an existing validator consensus key into a
// gnokey keybase, so `gnokms gnokey <name>` can sign with it. It keeps the
// validator's key and address: no on-chain change is needed.
//
// gno ships no tool for this: `gnokey add --recover` derives a new secp256k1
// key from a mnemonic, and `gnokey import` only reads an armored key. This
// tool reads one of:
//
//   - a gnoland key file (priv_validator_key.json, any key type known to the
//     gno version this tool is built against), or
//   - a tmkms softsign consensus key (base64 of the 32-byte ed25519 seed).
//
// It prints the address and public key, and refuses to write when
// -expect-address is set and does not match. With -dry-run it writes nothing.
//
// Build it against the gno version the validator runs (go.mod pins it).
package main

import (
	stded25519 "crypto/ed25519"
	"encoding/base64"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"syscall"

	"github.com/gnolang/gno/tm2/pkg/bft/privval/signer/local"
	"github.com/gnolang/gno/tm2/pkg/commands"
	"github.com/gnolang/gno/tm2/pkg/crypto"
	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519"
	"github.com/gnolang/gno/tm2/pkg/crypto/keys"
)

type config struct {
	privValidatorKey string
	tmkmsKey         string
	home             string
	name             string
	expectAddress    string
	passwordStdin    bool
	dryRun           bool
}

func main() {
	if err := run(os.Args[1:], os.Stdin, os.Stdout, os.Stderr); err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}

func run(args []string, stdin io.Reader, stdout, stderr io.Writer) error {
	var cfg config
	fs := flag.NewFlagSet("gnokms-import-key", flag.ContinueOnError)
	fs.SetOutput(stderr)
	fs.StringVar(&cfg.privValidatorKey, "priv-validator-key", "", "gnoland key file to import (priv_validator_key.json)")
	fs.StringVar(&cfg.tmkmsKey, "tmkms-key", "", "tmkms softsign consensus key to import (base64 32-byte ed25519 seed)")
	fs.StringVar(&cfg.home, "home", "", "gnokey keybase directory (the -home given to gnokms gnokey)")
	fs.StringVar(&cfg.name, "name", "validator", "key name in the keybase")
	fs.StringVar(&cfg.expectAddress, "expect-address", "", "refuse to import unless the key has this g1 address")
	fs.BoolVar(&cfg.passwordStdin, "password-stdin", false, "read the keybase password from the first line of stdin instead of the terminal")
	fs.BoolVar(&cfg.dryRun, "dry-run", false, "print the key's address and public key, write nothing")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if fs.NArg() != 0 {
		return fmt.Errorf("unexpected arguments: %v", fs.Args())
	}

	priv, err := loadKey(cfg)
	if err != nil {
		return err
	}
	pub := priv.PubKey()
	addr := pub.Address().String()
	fmt.Fprintf(stdout, "address: %s\npubkey:  %s\ntype:    %T\n", addr, crypto.PubKeyToBech32(pub), priv)

	if cfg.expectAddress != "" && cfg.expectAddress != addr {
		return fmt.Errorf("key address %s does not match -expect-address %s", addr, cfg.expectAddress)
	}
	if cfg.dryRun {
		fmt.Fprintln(stdout, "dry run: nothing written")
		return nil
	}
	if cfg.home == "" {
		return errors.New("-home is required")
	}

	password, err := readPassword(cfg.passwordStdin, stdin)
	if err != nil {
		return err
	}
	// The keybase holds the encrypted consensus key: keep it private to this
	// user (goleveldb would create it 0755/0644).
	syscall.Umask(0o077)
	if err := os.MkdirAll(cfg.home, 0o700); err != nil {
		return err
	}
	kb, err := keys.NewKeyBaseFromDir(cfg.home)
	if err != nil {
		return err
	}
	if err := kb.ImportPrivKey(cfg.name, priv, password); err != nil {
		return fmt.Errorf("import into %s: %w", cfg.home, err)
	}
	fmt.Fprintf(stdout, "imported as %q in %s\n", cfg.name, cfg.home)
	return nil
}

func loadKey(cfg config) (crypto.PrivKey, error) {
	switch {
	case cfg.privValidatorKey != "" && cfg.tmkmsKey != "":
		return nil, errors.New("give only one of -priv-validator-key and -tmkms-key")
	case cfg.privValidatorKey != "":
		fk, err := local.LoadFileKey(cfg.privValidatorKey)
		if err != nil {
			return nil, err
		}
		return fk.PrivKey, nil
	case cfg.tmkmsKey != "":
		raw, err := os.ReadFile(cfg.tmkmsKey)
		if err != nil {
			return nil, err
		}
		return ed25519FromTmkmsSeed(raw)
	default:
		return nil, errors.New("give -priv-validator-key or -tmkms-key")
	}
}

// ed25519FromTmkmsSeed decodes a tmkms softsign key file (key_format "base64"):
// base64 of the 32-byte ed25519 seed. gnoland stores the 64-byte seed||pubkey
// form, which this rebuilds.
func ed25519FromTmkmsSeed(raw []byte) (crypto.PrivKey, error) {
	seed, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(raw)))
	if err != nil {
		return nil, fmt.Errorf("tmkms key is not base64: %w", err)
	}
	if len(seed) != stded25519.SeedSize {
		return nil, fmt.Errorf("tmkms key is %d bytes, want a %d-byte ed25519 seed", len(seed), stded25519.SeedSize)
	}
	var pk ed25519.PrivKeyEd25519
	copy(pk[:], stded25519.NewKeyFromSeed(seed))
	return pk, nil
}

func readPassword(fromStdin bool, stdin io.Reader) (string, error) {
	var pass string
	if fromStdin {
		line, err := readLine(stdin)
		if err != nil {
			return "", err
		}
		pass = line
	} else {
		cio := commands.NewDefaultIO()
		p, err := cio.GetPassword("Keybase password:", false)
		if err != nil {
			return "", err
		}
		again, err := cio.GetPassword("Repeat password:", false)
		if err != nil {
			return "", err
		}
		if p != again {
			return "", errors.New("passwords do not match")
		}
		pass = p
	}
	if pass == "" {
		return "", errors.New("empty keybase password")
	}
	return pass, nil
}

// readLine reads one line the way gnokms reads its password: it must end with
// '\n', and every other byte is kept. A '\r' is refused, since gnokms would keep
// it and then fail to decrypt the keybase.
func readLine(r io.Reader) (string, error) {
	var b strings.Builder
	buf := make([]byte, 1)
	for {
		n, err := r.Read(buf)
		if n == 1 {
			if buf[0] == '\n' {
				break
			}
			if buf[0] == '\r' {
				return "", errors.New("password line contains '\\r' (CRLF file?): gnokms would not decrypt it")
			}
			b.WriteByte(buf[0])
		}
		if err == io.EOF {
			return "", errors.New("password line has no trailing newline: gnokms needs one")
		}
		if err != nil {
			return "", err
		}
	}
	return b.String(), nil
}
