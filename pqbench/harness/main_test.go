package main

import (
	"fmt"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gnolang/gno/tm2/pkg/bft/config"
	"github.com/gnolang/gno/tm2/pkg/bft/privval/signer/local"
	bft "github.com/gnolang/gno/tm2/pkg/bft/types"
	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519"
	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519mldsa65"
	"github.com/gnolang/gno/tm2/pkg/crypto/keys"
)

func TestGen(t *testing.T) {
	for _, scheme := range []string{"ed25519", "ed25519mldsa65", "mixed"} {
		t.Run(scheme, func(t *testing.T) {
			dir := t.TempDir()
			require.NoError(t, cmdGen([]string{"-n", "3", "-scheme", scheme, "-dir", dir}))

			gen, err := bft.GenesisDocFromFile(filepath.Join(dir, "genesis.json"))
			require.NoError(t, err)
			require.Len(t, gen.Validators, 3)
			assert.Len(t, gen.ConsensusParams.Validator.PubKeyTypeURLs, 2)

			for i, v := range gen.Validators {
				nd := filepath.Join(dir, fmt.Sprintf("node%d", i))
				fk, err := local.LoadFileKey(filepath.Join(nd, "secrets", "priv_validator_key.json"))
				require.NoError(t, err)
				assert.True(t, fk.PubKey.Equals(v.PubKey))

				wantML := scheme == "ed25519mldsa65" || (scheme == "mixed" && i%2 == 1)
				_, isML := v.PubKey.(ed25519mldsa65.PubKeyEd25519MLDSA65)
				_, isEd := v.PubKey.(ed25519.PubKeyEd25519)
				assert.Equal(t, wantML, isML)
				assert.Equal(t, !wantML, isEd)

				cfg, err := config.LoadOrMakeConfigWithOptions(nd)
				require.NoError(t, err)
				assert.NotEmpty(t, cfg.P2P.PersistentPeers)
			}
		})
	}
}

func TestSecrets(t *testing.T) {
	dir := t.TempDir()
	require.NoError(t, cmdSecrets([]string{"-scheme", "ed25519mldsa65", "-dir", dir}))
	fk, err := local.LoadFileKey(filepath.Join(dir, "priv_validator_key.json"))
	require.NoError(t, err)
	_, ok := fk.PrivKey.(ed25519mldsa65.PrivKeyEd25519MLDSA65)
	assert.True(t, ok)
}

// TestKMSKey checks that a composite validator key survives the keybase that
// gnokms signs from: imported, then a keybase signature verifies against the
// node's public key.
func TestKMSKey(t *testing.T) {
	dir, home := t.TempDir(), t.TempDir()
	require.NoError(t, cmdSecrets([]string{"-scheme", "ed25519mldsa65", "-dir", dir}))
	keyFile := filepath.Join(dir, "priv_validator_key.json")
	require.NoError(t, cmdKMSKey([]string{"-key", keyFile, "-home", home, "-password", "pw"}))
	fk, err := local.LoadFileKey(keyFile)
	require.NoError(t, err)

	kb, err := keys.NewKeyBaseFromDir(home)
	require.NoError(t, err)
	msg := []byte("vote sign bytes")
	sig, pub, err := kb.Sign("validator", "pw", msg)
	require.NoError(t, err)
	assert.Equal(t, ed25519mldsa65.SignatureSize, len(sig))
	assert.True(t, pub.Equals(fk.PubKey))
	assert.True(t, fk.PubKey.VerifyBytes(msg, sig))
}

func TestMedian(t *testing.T) {
	assert.Equal(t, 2.0, median([]float64{3, 1, 2}))
	assert.Equal(t, 2.5, median([]float64{4, 1, 2, 3}))
	assert.Equal(t, 0.0, median(nil))
}

func TestPeerPlan(t *testing.T) {
	for _, tc := range []struct{ n, out, want int }{{10, 0, 9}, {10, 9, 9}, {10, 1, 1}, {30, 3, 3}, {30, 5, 5}} {
		plan := peerPlan(tc.n, tc.out)
		reach := map[int]bool{0: true}
		for i, dials := range plan {
			if len(dials) != tc.want {
				t.Fatalf("n=%d out=%d node %d dials %d, want %d", tc.n, tc.out, i, len(dials), tc.want)
			}
			seen := map[int]bool{}
			for _, j := range dials {
				if j == i || seen[j] || j < 0 || j >= tc.n {
					t.Fatalf("n=%d out=%d node %d: bad peer %d", tc.n, tc.out, i, j)
				}
				seen[j] = true
			}
		}
		for changed := true; changed; { // undirected reachability from node 0
			changed = false
			for i, dials := range plan {
				for _, j := range dials {
					if reach[i] != reach[j] {
						reach[i], reach[j], changed = true, true, true
					}
				}
			}
		}
		if len(reach) != tc.n {
			t.Fatalf("n=%d out=%d: graph not connected (%d reachable)", tc.n, tc.out, len(reach))
		}
	}
}
