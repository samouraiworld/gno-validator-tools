package main

import (
	"bytes"
	stded25519 "crypto/ed25519"
	"encoding/base64"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519"
	"github.com/gnolang/gno/tm2/pkg/crypto/keys"
)

// writeKeys writes the same ed25519 key as a tmkms softsign file and as a
// gnoland priv_validator_key.json, and returns both paths and the address.
func writeKeys(t *testing.T) (tmkmsPath, pvkPath, addr string) {
	t.Helper()
	dir := t.TempDir()
	seed := bytes.Repeat([]byte{7}, stded25519.SeedSize)
	var pk ed25519.PrivKeyEd25519
	copy(pk[:], stded25519.NewKeyFromSeed(seed))
	addr = pk.PubKey().Address().String()

	tmkmsPath = filepath.Join(dir, "consensus.key")
	if err := os.WriteFile(tmkmsPath, []byte(base64.StdEncoding.EncodeToString(seed)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	pvkPath = filepath.Join(dir, "priv_validator_key.json")
	pvk := `{"address":"` + addr + `","pub_key":{"@type":"/tm.PubKeyEd25519","value":"` +
		base64.StdEncoding.EncodeToString(pk[32:]) + `"},"priv_key":{"@type":"/tm.PrivKeyEd25519","value":"` +
		base64.StdEncoding.EncodeToString(pk[:]) + `"}}`
	if err := os.WriteFile(pvkPath, []byte(pvk), 0o600); err != nil {
		t.Fatal(err)
	}
	return tmkmsPath, pvkPath, addr
}

func TestTmkmsAndKeyFileGiveSameAddress(t *testing.T) {
	tmkmsPath, pvkPath, addr := writeKeys(t)
	for _, args := range [][]string{
		{"-tmkms-key", tmkmsPath, "-dry-run", "-expect-address", addr},
		{"-priv-validator-key", pvkPath, "-dry-run", "-expect-address", addr},
	} {
		var out bytes.Buffer
		if err := run(args, strings.NewReader(""), &out, &out); err != nil {
			t.Fatalf("%v: %v", args, err)
		}
		if !strings.Contains(out.String(), "address: "+addr) {
			t.Fatalf("%v: output %q lacks address %s", args, out.String(), addr)
		}
	}
}

func TestImportThenSign(t *testing.T) {
	tmkmsPath, _, addr := writeKeys(t)
	home := filepath.Join(t.TempDir(), "kb")
	var out bytes.Buffer
	args := []string{"-tmkms-key", tmkmsPath, "-home", home, "-expect-address", addr, "-password-stdin"}
	if err := run(args, strings.NewReader("secret\n"), &out, &out); err != nil {
		t.Fatal(err)
	}
	kb, err := keys.NewKeyBaseFromDir(home)
	if err != nil {
		t.Fatal(err)
	}
	info, err := kb.GetByNameOrAddress("validator")
	if err != nil {
		t.Fatal(err)
	}
	if got := info.GetAddress().String(); got != addr {
		t.Fatalf("keybase address %s, want %s", got, addr)
	}
	sig, pub, err := kb.Sign("validator", "secret", []byte("msg"))
	if err != nil {
		t.Fatal(err)
	}
	if !pub.VerifyBytes([]byte("msg"), sig) {
		t.Fatal("signature does not verify")
	}
	if fi, err := os.Stat(home); err != nil || fi.Mode().Perm() != 0o700 {
		t.Fatalf("keybase dir mode: %v %v, want 0700", fi.Mode().Perm(), err)
	}
	// A second import under the same name must not overwrite the key.
	if err := run(args, strings.NewReader("secret\n"), &out, &out); err == nil {
		t.Fatal("second import succeeded, want a refusal")
	}
}

func TestRefusals(t *testing.T) {
	tmkmsPath, pvkPath, _ := writeKeys(t)
	short := filepath.Join(t.TempDir(), "short.key")
	if err := os.WriteFile(short, []byte(base64.StdEncoding.EncodeToString([]byte("too short"))), 0o600); err != nil {
		t.Fatal(err)
	}
	cases := map[string][]string{
		"wrong address":  {"-tmkms-key", tmkmsPath, "-dry-run", "-expect-address", "g1wrong"},
		"both sources":   {"-tmkms-key", tmkmsPath, "-priv-validator-key", pvkPath, "-dry-run"},
		"no source":      {"-dry-run"},
		"short seed":     {"-tmkms-key", short, "-dry-run"},
		"no home":        {"-tmkms-key", tmkmsPath, "-password-stdin"},
		"empty password": {"-tmkms-key", tmkmsPath, "-home", t.TempDir(), "-password-stdin"},
	}
	for name, args := range cases {
		var out bytes.Buffer
		if err := run(args, strings.NewReader("\n"), &out, &out); err == nil {
			t.Errorf("%s: no error", name)
		}
	}
	// Password lines gnokms could not use: no trailing newline, or a CRLF line.
	for name, in := range map[string]string{"no newline": "secret", "crlf": "secret\r\n"} {
		home := filepath.Join(t.TempDir(), "kb")
		var out bytes.Buffer
		args := []string{"-tmkms-key", tmkmsPath, "-home", home, "-password-stdin"}
		if err := run(args, strings.NewReader(in), &out, &out); err == nil {
			t.Errorf("%s password: no error", name)
		}
		if _, err := os.Stat(home); err == nil {
			t.Errorf("%s password: keybase created before the password was checked", name)
		}
	}
}
