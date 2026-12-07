package main

import (
	"testing"

	"github.com/gnolang/gno/tm2/pkg/crypto"
	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519"
	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519mldsa65"
	"github.com/gnolang/gno/tm2/pkg/crypto/mldsa65"
)

// Sign and verify cost per validator key type, on a message the size of a
// vote's sign bytes (~120 B). Run with:
//
//	go test ./misc/pqbench/ -run '^$' -bench SignVerify -benchmem -count 5
func BenchmarkSignVerify(b *testing.B) {
	msg := make([]byte, 120)
	for i := range msg {
		msg[i] = byte(i)
	}
	keys := []struct {
		name string
		priv crypto.PrivKey
	}{
		{"ed25519", ed25519.GenPrivKey()},
		{"mldsa65", mldsa65.GenPrivKey()},
		{"ed25519mldsa65", ed25519mldsa65.GenPrivKey()},
	}
	for _, k := range keys {
		sig, err := k.priv.Sign(msg)
		if err != nil {
			b.Fatal(err)
		}
		pub := k.priv.PubKey()
		b.Run(k.name+"/sign", func(b *testing.B) {
			for i := 0; i < b.N; i++ {
				if _, err := k.priv.Sign(msg); err != nil {
					b.Fatal(err)
				}
			}
		})
		b.Run(k.name+"/verify", func(b *testing.B) {
			for i := 0; i < b.N; i++ {
				if !pub.VerifyBytes(msg, sig) {
					b.Fatal("verify failed")
				}
			}
		})
		b.Logf("%s: pubkey %d B, signature %d B", k.name, len(pub.Bytes()), len(sig))
	}
}
