// Command pqbench sets up and measures a local multi-validator gnoland network
// to compare ed25519 validator consensus keys with the composite ed25519 +
// ML-DSA-65 key of gnolang/gno#6574.
//
//	pqbench gen     -n 10 -scheme ed25519mldsa65 -outbound 5 -dir /tmp/net -port 40000
//	pqbench measure -dir /tmp/net -n 10 -port 40000 -pids <pid0,...,pid9> -from 5 -heights 30 -out result.json
//
// gen writes, for each node i, <dir>/node<i>/{config/config.toml,secrets/*},
// and one shared <dir>/genesis.json with all validators at power 10 and
// ValidatorParams.PubKeyTypeURLs listing ed25519 and the composite
// ed25519 + ML-DSA-65 key. -scheme is ed25519, ed25519mldsa65 (composite) or
// mixed (even nodes ed25519, odd nodes composite). With -outbound 0 (default)
// every node is a persistent peer of every other (full mesh); with -outbound k
// node i dials its ring neighbour plus k-1 random peers. Nodes sign locally;
// run.sh with KMS=1 points them at a gnokms remote signer instead.
//
// Other subcommands: tmnode runs a tm2 kvstore node (same consensus and p2p,
// no GnoVM), valkey writes one validator key file, secrets writes a gnoland
// secrets directory, kmskey imports a validator key into a gnokey keybase.
//
// measure polls every node's RPC and /proc entry and reports, per height and
// per node: block and commit bytes, /commit response bytes, block time, vote
// and data channel bytes (needs the per-channel counters patch in
// tm2/pkg/p2p/conn), CPU seconds and RSS.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"math/rand"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/gnolang/gno/gno.land/pkg/gnoland"
	"github.com/gnolang/gno/tm2/pkg/amino"
	abci "github.com/gnolang/gno/tm2/pkg/bft/abci/types"
	"github.com/gnolang/gno/tm2/pkg/bft/config"
	"github.com/gnolang/gno/tm2/pkg/bft/node"
	"github.com/gnolang/gno/tm2/pkg/bft/privval/signer/local"
	fstate "github.com/gnolang/gno/tm2/pkg/bft/privval/state"
	ctypes "github.com/gnolang/gno/tm2/pkg/bft/rpc/core/types"
	bft "github.com/gnolang/gno/tm2/pkg/bft/types"
	"github.com/gnolang/gno/tm2/pkg/crypto"
	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519"
	"github.com/gnolang/gno/tm2/pkg/crypto/ed25519mldsa65"
	"github.com/gnolang/gno/tm2/pkg/crypto/keys"
	"github.com/gnolang/gno/tm2/pkg/events"
	p2ptypes "github.com/gnolang/gno/tm2/pkg/p2p/types"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: pqbench gen|measure|nodekey|valkey [flags]")
		os.Exit(2)
	}
	var err error
	switch os.Args[1] {
	case "gen":
		err = cmdGen(os.Args[2:])
	case "measure":
		err = cmdMeasure(os.Args[2:])
	case "valkey":
		err = cmdValKey(os.Args[2:])
	case "secrets":
		err = cmdSecrets(os.Args[2:])
	case "tmnode":
		err = cmdTMNode(os.Args[2:])
	case "kmskey":
		err = cmdKMSKey(os.Args[2:])
	default:
		err = fmt.Errorf("unknown command %q", os.Args[1])
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}

// ---- key and genesis generation ----

// cmdKMSKey imports a node's validator key (priv_validator_key.json, any key
// type) into a gnokey keybase, so `gnokms gnokey <name>` can sign with it.
func cmdKMSKey(args []string) error {
	fs := flag.NewFlagSet("kmskey", flag.ExitOnError)
	keyFile := fs.String("key", "", "priv_validator_key.json")
	home := fs.String("home", "", "keybase directory")
	name := fs.String("name", "validator", "key name in the keybase")
	password := fs.String("password", "", "keybase encryption password")
	fs.Parse(args)
	fk, err := local.LoadFileKey(*keyFile)
	if err != nil {
		return err
	}
	kb, err := keys.NewKeyBaseFromDir(*home)
	if err != nil {
		return err
	}
	if err := kb.ImportPrivKey(*name, fk.PrivKey, *password); err != nil {
		return err
	}
	fmt.Printf("imported %s (%T) as %q in %s\n", fk.Address, fk.PrivKey, *name, *home)
	return nil
}

func genPrivKey(scheme string, i int) crypto.PrivKey {
	switch scheme {
	case "ed25519":
		return ed25519.GenPrivKey()
	case "ed25519mldsa65":
		return ed25519mldsa65.GenPrivKey()
	case "mixed": // even index ed25519, odd index composite ed25519 + ML-DSA-65
		if i%2 == 0 {
			return ed25519.GenPrivKey()
		}
		return ed25519mldsa65.GenPrivKey()
	}
	panic("unknown scheme " + scheme)
}

func writeJSON(path string, v any) error {
	bz, err := amino.MarshalJSONIndent(v, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	return os.WriteFile(path, bz, 0o600)
}

// writeValKey writes a priv_validator_key.json for priv, in the same amino
// JSON shape as local.FileKey.
func writeValKey(path string, priv crypto.PrivKey) error {
	return writeJSON(path, &local.FileKey{PrivKey: priv, PubKey: priv.PubKey(), Address: priv.PubKey().Address()})
}

// cmdValKey writes one validator key file of the given scheme and prints its
// address and bech32 pubkey (used for the devnet re-key).
func cmdValKey(args []string) error {
	fs := flag.NewFlagSet("valkey", flag.ExitOnError)
	scheme := fs.String("scheme", "ed25519mldsa65", "ed25519 or ed25519mldsa65")
	out := fs.String("out", "priv_validator_key.json", "output file")
	fs.Parse(args)
	priv := genPrivKey(*scheme, 0)
	if err := writeValKey(*out, priv); err != nil {
		return err
	}
	fmt.Printf("address=%s\npubkey=%s\n", priv.PubKey().Address(), crypto.PubKeyToBech32(priv.PubKey()))
	return nil
}

// cmdSecrets writes a full gnoland secrets dir (node key, validator key of the
// given scheme, fresh sign state), the layout `gnoland secrets init` makes.
func cmdSecrets(args []string) error {
	fs := flag.NewFlagSet("secrets", flag.ExitOnError)
	scheme := fs.String("scheme", "ed25519mldsa65", "ed25519 or ed25519mldsa65")
	dir := fs.String("dir", "", "secrets directory")
	fs.Parse(args)
	if *dir == "" {
		return fmt.Errorf("-dir is required")
	}
	if err := writeJSON(filepath.Join(*dir, "node_key.json"), p2ptypes.GenerateNodeKey()); err != nil {
		return err
	}
	priv := genPrivKey(*scheme, 0)
	if err := writeValKey(filepath.Join(*dir, "priv_validator_key.json"), priv); err != nil {
		return err
	}
	_, err := fstate.GeneratePersistedFileState(filepath.Join(*dir, "priv_validator_state.json"))
	return err
}

func cmdGen(args []string) error {
	fs := flag.NewFlagSet("gen", flag.ExitOnError)
	n := fs.Int("n", 4, "number of validators")
	scheme := fs.String("scheme", "ed25519", "ed25519, ed25519mldsa65 or mixed")
	outbound := fs.Int("outbound", 0, "persistent peers each node dials (0 = full mesh); node i dials i+1 (ring) plus random others, seed 42, so the mean degree is about 2*outbound")
	dir := fs.String("dir", "", "output directory")
	port := fs.Int("port", 40000, "base port: node i uses p2p port+2i, rpc port+2i+1")
	timeoutCommit := fs.Duration("timeout-commit", 5*time.Second, "consensus timeout_commit")
	fs.Parse(args)
	if *dir == "" {
		return fmt.Errorf("-dir is required")
	}

	type node struct {
		dir string
		id  p2ptypes.ID
		p2p int
	}
	nodes := make([]node, *n)
	vals := make([]bft.GenesisValidator, *n)
	for i := range nodes {
		nd := filepath.Join(*dir, fmt.Sprintf("node%d", i))
		sec := filepath.Join(nd, "secrets")
		nk := p2ptypes.GenerateNodeKey()
		if err := writeJSON(filepath.Join(sec, "node_key.json"), nk); err != nil {
			return err
		}
		priv := genPrivKey(*scheme, i)
		if err := writeValKey(filepath.Join(sec, "priv_validator_key.json"), priv); err != nil {
			return err
		}
		if _, err := fstate.GeneratePersistedFileState(filepath.Join(sec, "priv_validator_state.json")); err != nil {
			return err
		}
		nodes[i] = node{dir: nd, id: nk.ID(), p2p: *port + 2*i}
		vals[i] = bft.GenesisValidator{
			Address: priv.PubKey().Address(),
			PubKey:  priv.PubKey(),
			Power:   10,
			Name:    fmt.Sprintf("val%d", i),
		}
	}

	dials := peerPlan(*n, *outbound)
	for i, nd := range nodes {
		var peers []string
		for _, j := range dials[i] {
			o := nodes[j]
			peers = append(peers, fmt.Sprintf("%s@127.0.0.1:%d", o.id, o.p2p))
		}
		cfg := config.DefaultConfig()
		cfg.Moniker = fmt.Sprintf("val%d", i)
		cfg.P2P.ListenAddress = fmt.Sprintf("tcp://127.0.0.1:%d", nd.p2p)
		cfg.P2P.ExternalAddress = fmt.Sprintf("127.0.0.1:%d", nd.p2p)
		cfg.P2P.PersistentPeers = strings.Join(peers, ",")
		cfg.P2P.PeerExchange = false
		cfg.P2P.AllowDuplicateIP = true
		cfg.P2P.MaxNumOutboundPeers = uint64(*n)
		cfg.P2P.MaxNumInboundPeers = uint64(*n)
		cfg.RPC.ListenAddress = fmt.Sprintf("tcp://127.0.0.1:%d", nd.p2p+1)
		// Same consensus timings as gno-validator-tools/devnet/config.toml.
		cfg.Consensus.TimeoutPropose = 3 * time.Second
		cfg.Consensus.TimeoutPrevote = time.Second
		cfg.Consensus.TimeoutPrecommit = time.Second
		cfg.Consensus.TimeoutCommit = *timeoutCommit
		cfg.Consensus.PeerGossipSleepDuration = 100 * time.Millisecond
		if err := os.MkdirAll(filepath.Join(nd.dir, "config"), 0o700); err != nil {
			return err
		}
		if err := config.WriteConfigFile(filepath.Join(nd.dir, "config", "config.toml"), cfg); err != nil {
			return err
		}
	}

	gen := &bft.GenesisDoc{
		GenesisTime: time.Now().Add(15 * time.Second).UTC(),
		ChainID:     "dev",
		ConsensusParams: abci.ConsensusParams{
			Block: &abci.BlockParams{
				MaxTxBytes:   1_000_000,
				MaxDataBytes: 2_000_000,
				MaxGas:       3_000_000_000,
				TimeIotaMS:   100,
			},
			Validator: &abci.ValidatorParams{PubKeyTypeURLs: []string{
				amino.GetTypeURL(ed25519.PubKeyEd25519{}),
				amino.GetTypeURL(ed25519mldsa65.PubKeyEd25519MLDSA65{}),
			}},
		},
		Validators: vals,
		AppState:   gnoland.DefaultGenState(),
	}
	if err := gen.SaveAs(filepath.Join(*dir, "genesis.json")); err != nil {
		return err
	}
	fmt.Printf("generated %d %s validators in %s\n", *n, *scheme, *dir)
	return nil
}

// ---- measurement ----

func rpcGet(url string, out any) (int, error) {
	resp, err := http.Get(url)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	bz, err := io.ReadAll(resp.Body)
	if err != nil {
		return 0, err
	}
	var env struct {
		Result json.RawMessage `json:"result"`
		Error  json.RawMessage `json:"error"`
	}
	if err := json.Unmarshal(bz, &env); err != nil {
		return len(bz), err
	}
	if len(env.Error) > 0 && string(env.Error) != "null" {
		return len(bz), fmt.Errorf("rpc error: %s", env.Error)
	}
	if out != nil {
		if err := amino.UnmarshalJSON(env.Result, out); err != nil {
			return len(bz), err
		}
	}
	return len(bz), nil
}

type chanTotals struct {
	SentWire, SentMsgs, SentMsgBytes, RecvMsgs, RecvMsgBytes, RecvMax int64
}

type sample struct {
	Height int64
	Time   time.Time
	CPU    float64 // seconds, user+system
	RSSKB  int64
	Chans  map[byte]*chanTotals
	Peers  int
	WALB   int64
}

func procStats(pid int) (float64, int64) {
	bz, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	if err != nil {
		return 0, 0
	}
	s := string(bz)
	f := strings.Fields(s[strings.LastIndex(s, ")")+2:])
	ut, _ := strconv.ParseFloat(f[11], 64)
	st, _ := strconv.ParseFloat(f[12], 64)
	var rss int64
	st2, _ := os.ReadFile(fmt.Sprintf("/proc/%d/status", pid))
	for _, l := range strings.Split(string(st2), "\n") {
		if strings.HasPrefix(l, "VmRSS:") {
			rss, _ = strconv.ParseInt(strings.Fields(l)[1], 10, 64)
		}
	}
	return (ut + st) / 100, rss // USER_HZ = 100 on linux/amd64
}

func dirSize(path string) int64 {
	var total int64
	filepath.Walk(path, func(_ string, info os.FileInfo, err error) error {
		if err == nil && !info.IsDir() {
			total += info.Size()
		}
		return nil
	})
	return total
}

func takeSample(rpc string, pid int, walDir string) (*sample, error) {
	var st ctypes.ResultStatus
	if _, err := rpcGet(rpc+"/status", &st); err != nil {
		return nil, err
	}
	var ni ctypes.ResultNetInfo
	if _, err := rpcGet(rpc+"/net_info", &ni); err != nil {
		return nil, err
	}
	s := &sample{Height: st.SyncInfo.LatestBlockHeight, Time: time.Now(), Chans: map[byte]*chanTotals{}, Peers: ni.NPeers}
	for _, p := range ni.Peers {
		for _, c := range p.ConnectionStatus.Channels {
			t := s.Chans[c.ID]
			if t == nil {
				t = &chanTotals{}
				s.Chans[c.ID] = t
			}
			t.SentWire += c.SentWireBytes
			t.SentMsgs += c.SentMsgs
			t.SentMsgBytes += c.SentMsgBytes
			t.RecvMsgs += c.RecvMsgs
			t.RecvMsgBytes += c.RecvMsgBytes
			if c.RecvMsgMax > t.RecvMax {
				t.RecvMax = c.RecvMsgMax
			}
		}
	}
	s.CPU, s.RSSKB = procStats(pid)
	s.WALB = dirSize(walDir)
	return s, nil
}

type nodeRef struct {
	RPC string
	PID int
	WAL string
}

// Result is what measure writes as JSON.
type Result struct {
	Nodes      int
	Heights    [2]int64
	PerHeight  []HeightRow
	PerNode    []NodeRow
	VoteMsgMax int64
}

type HeightRow struct {
	Height      int64
	BlockBytes  int
	CommitBytes int
	CommitSigs  int
	CommitRound int // round of the commit for the previous height (> 0 means round 0 failed)
	CommitRPC   int // bytes of the /commit JSON response
	BlockRPC    int // bytes of the /block JSON response
	BlockTimeMS int64
}

type NodeRow struct {
	Node           int
	Heights        int64
	CPUPerHeight   float64 // seconds
	RSSKB          int64
	VoteSentPerH   float64 // bytes on channel 0x22, wire, summed over peers
	VoteMsgsPerH   float64
	VoteMsgAvg     float64
	DataSentPerH   float64 // channel 0x21
	StateSentPerH  float64 // channel 0x20
	AllSentPerH    float64
	WALBytesPerH   float64
	VoteRecvMsgMax int64
	Peers          int
}

func cmdMeasure(args []string) error {
	fs := flag.NewFlagSet("measure", flag.ExitOnError)
	dir := fs.String("dir", "", "network directory (from gen)")
	port := fs.Int("port", 40000, "base port used by gen")
	n := fs.Int("n", 4, "number of nodes")
	pids := fs.String("pids", "", "comma-separated pids of node0..nodeN-1")
	heights := fs.Int64("heights", 20, "heights to measure")
	from := fs.Int64("from", 3, "start measuring once this height is reached")
	out := fs.String("out", "", "write JSON result here")
	rpcs := fs.String("rpcs", "", "comma-separated RPC URLs (overrides -dir/-port/-n)")
	wals := fs.String("wals", "", "comma-separated WAL dirs, with -rpcs")
	fs.Parse(args)

	// Docker devnet: explicit RPC URLs, host pids and WAL dirs.
	if *rpcs != "" {
		rl, wl, pl := strings.Split(*rpcs, ","), strings.Split(*wals, ","), strings.Split(*pids, ",")
		if len(wl) != len(rl) || len(pl) != len(rl) {
			return fmt.Errorf("-rpcs, -wals and -pids must have the same length")
		}
		refs := make([]nodeRef, len(rl))
		for i := range rl {
			pid, _ := strconv.Atoi(pl[i])
			refs[i] = nodeRef{RPC: rl[i], PID: pid, WAL: wl[i]}
		}
		return measure(refs, *from, *heights, *out)
	}

	pl := strings.Split(*pids, ",")
	if len(pl) != *n {
		return fmt.Errorf("need %d pids, got %d", *n, len(pl))
	}
	refs := make([]nodeRef, *n)
	for i := range refs {
		pid, _ := strconv.Atoi(pl[i])
		refs[i] = nodeRef{
			RPC: fmt.Sprintf("http://127.0.0.1:%d", *port+2*i+1),
			PID: pid,
			WAL: filepath.Join(*dir, fmt.Sprintf("node%d", i), "wal"),
		}
	}
	return measure(refs, *from, *heights, *out)
}

func waitHeight(rpc string, h int64, timeout time.Duration) error {
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		var st ctypes.ResultStatus
		if _, err := rpcGet(rpc+"/status", &st); err == nil && st.SyncInfo.LatestBlockHeight >= h {
			return nil
		}
		time.Sleep(200 * time.Millisecond)
	}
	return fmt.Errorf("height %d not reached on %s within %s", h, rpc, timeout)
}

func measure(refs []nodeRef, from, heights int64, out string) error {
	if err := waitHeight(refs[0].RPC, from, 10*time.Minute); err != nil {
		return err
	}
	start := make([]*sample, len(refs))
	for i, r := range refs {
		s, err := takeSample(r.RPC, r.PID, r.WAL)
		if err != nil {
			return fmt.Errorf("node %d: %w", i, err)
		}
		start[i] = s
	}
	h0 := start[0].Height
	target := h0 + heights
	fmt.Fprintf(os.Stderr, "measuring heights %d..%d on %d nodes\n", h0, target, len(refs))
	if err := waitHeight(refs[0].RPC, target, time.Duration(heights)*2*time.Minute); err != nil {
		return err
	}
	res := Result{Nodes: len(refs), Heights: [2]int64{h0, target}}
	for i, r := range refs {
		e, err := takeSample(r.RPC, r.PID, r.WAL)
		if err != nil {
			return fmt.Errorf("node %d: %w", i, err)
		}
		s := start[i]
		dh := float64(e.Height - s.Height)
		if dh <= 0 {
			return fmt.Errorf("node %d made no progress", i)
		}
		d := func(id byte, f func(*chanTotals) int64) float64 {
			a, b := s.Chans[id], e.Chans[id]
			if a == nil || b == nil {
				return 0
			}
			return float64(f(b) - f(a))
		}
		wire := func(c *chanTotals) int64 { return c.SentWire }
		row := NodeRow{
			Node:          i,
			Heights:       e.Height - s.Height,
			CPUPerHeight:  (e.CPU - s.CPU) / dh,
			RSSKB:         e.RSSKB,
			VoteSentPerH:  d(0x22, wire) / dh,
			VoteMsgsPerH:  d(0x22, func(c *chanTotals) int64 { return c.SentMsgs }) / dh,
			DataSentPerH:  d(0x21, wire) / dh,
			StateSentPerH: d(0x20, wire) / dh,
			WALBytesPerH:  float64(e.WALB-s.WALB) / dh,
			Peers:         e.Peers,
		}
		if c := e.Chans[0x22]; c != nil { // nil when the node has no peer
			row.VoteRecvMsgMax = c.RecvMax
		}
		if m := d(0x22, func(c *chanTotals) int64 { return c.SentMsgs }); m > 0 {
			row.VoteMsgAvg = d(0x22, func(c *chanTotals) int64 { return c.SentMsgBytes }) / m
		}
		for id := range e.Chans {
			row.AllSentPerH += d(id, wire) / dh
		}
		if row.VoteRecvMsgMax > res.VoteMsgMax {
			res.VoteMsgMax = row.VoteRecvMsgMax
		}
		res.PerNode = append(res.PerNode, row)
	}

	// Per-height block data, from node 0. Height h's block carries the
	// commit for h-1.
	var prev time.Time
	for h := h0; h <= target; h++ {
		var rb ctypes.ResultBlock
		blockRPC, err := rpcGet(fmt.Sprintf("%s/block?height=%d", refs[0].RPC, h), &rb)
		if err != nil {
			return err
		}
		commitRPC, err := rpcGet(fmt.Sprintf("%s/commit?height=%d", refs[0].RPC, h-1), nil)
		if err != nil {
			return err
		}
		bb, err := amino.MarshalSized(rb.Block)
		if err != nil {
			return err
		}
		cb, err := amino.MarshalSized(rb.Block.LastCommit)
		if err != nil {
			return err
		}
		sigs, round := 0, 0
		for _, p := range rb.Block.LastCommit.Precommits {
			if p != nil {
				sigs++
				round = p.Round
			}
		}
		row := HeightRow{Height: h, BlockBytes: len(bb), CommitBytes: len(cb), CommitSigs: sigs, CommitRound: round, CommitRPC: commitRPC, BlockRPC: blockRPC}
		if !prev.IsZero() {
			row.BlockTimeMS = rb.Block.Time.Sub(prev).Milliseconds()
		}
		prev = rb.Block.Time
		res.PerHeight = append(res.PerHeight, row)
	}

	printSummary(res)
	if out != "" {
		bz, _ := json.MarshalIndent(res, "", " ")
		return os.WriteFile(out, bz, 0o644)
	}
	return nil
}

func median(xs []float64) float64 {
	if len(xs) == 0 {
		return 0
	}
	s := append([]float64(nil), xs...)
	sort.Float64s(s)
	if len(s)%2 == 1 {
		return s[len(s)/2]
	}
	return (s[len(s)/2-1] + s[len(s)/2]) / 2
}

func printSummary(r Result) {
	col := func(f func(HeightRow) float64, skipFirst bool) []float64 {
		var xs []float64
		for i, h := range r.PerHeight {
			if skipFirst && i == 0 {
				continue
			}
			xs = append(xs, f(h))
		}
		return xs
	}
	ncol := func(f func(NodeRow) float64) []float64 {
		var xs []float64
		for _, n := range r.PerNode {
			xs = append(xs, f(n))
		}
		return xs
	}
	fmt.Printf("nodes=%d heights=%d..%d\n", r.Nodes, r.Heights[0], r.Heights[1])
	missing, late := 0, 0
	for _, h := range r.PerHeight {
		missing += r.Nodes - h.CommitSigs
		if h.CommitRound > 0 {
			late++
		}
	}
	fmt.Printf("precommits_missing_in_commits=%d commits_round_gt0=%d\n", missing, late)
	fmt.Printf("block_bytes_med=%.0f commit_bytes_med=%.0f commit_rpc_med=%.0f block_rpc_med=%.0f block_time_ms_med=%.0f\n",
		median(col(func(h HeightRow) float64 { return float64(h.BlockBytes) }, false)),
		median(col(func(h HeightRow) float64 { return float64(h.CommitBytes) }, false)),
		median(col(func(h HeightRow) float64 { return float64(h.CommitRPC) }, false)),
		median(col(func(h HeightRow) float64 { return float64(h.BlockRPC) }, false)),
		median(col(func(h HeightRow) float64 { return float64(h.BlockTimeMS) }, true)))
	fmt.Printf("per_node_med: vote_sent_B_per_h=%.0f vote_msgs_per_h=%.1f vote_msg_avg_B=%.0f data_sent_B_per_h=%.0f all_sent_B_per_h=%.0f cpu_ms_per_h=%.1f rss_MB=%.0f wal_B_per_h=%.0f\n",
		median(ncol(func(n NodeRow) float64 { return n.VoteSentPerH })),
		median(ncol(func(n NodeRow) float64 { return n.VoteMsgsPerH })),
		median(ncol(func(n NodeRow) float64 { return n.VoteMsgAvg })),
		median(ncol(func(n NodeRow) float64 { return n.DataSentPerH })),
		median(ncol(func(n NodeRow) float64 { return n.AllSentPerH })),
		1000*median(ncol(func(n NodeRow) float64 { return n.CPUPerHeight })),
		median(ncol(func(n NodeRow) float64 { return float64(n.RSSKB) / 1024 })),
		median(ncol(func(n NodeRow) float64 { return n.WALBytesPerH })))
	fmt.Printf("vote_recv_msg_max_B=%d\n", r.VoteMsgMax)
}

// cmdTMNode runs a tm2 node with the in-process kvstore app instead of the
// gno.land app: same consensus, p2p and commit code, no GnoVM, so a node fits
// in a fraction of the memory and 30+ validators run on one machine.
func cmdTMNode(args []string) error {
	fs := flag.NewFlagSet("tmnode", flag.ExitOnError)
	home := fs.String("data-dir", "", "node directory (from gen)")
	genesis := fs.String("genesis", "", "genesis.json")
	fs.Parse(args)
	cfg, err := config.LoadOrMakeConfigWithOptions(*home)
	if err != nil {
		return err
	}
	cfg.ProxyApp = "mock://kvstore"
	logger := slog.New(slog.NewJSONHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))
	n, err := node.DefaultNewNode(cfg, *genesis, events.NewEventSwitch(), logger)
	if err != nil {
		return err
	}
	if err := n.Start(); err != nil {
		return err
	}
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGTERM, syscall.SIGINT)
	<-sig
	return n.Stop()
}

// peerPlan returns, for each node, the nodes it dials as persistent peers.
// outbound <= 0 or >= n-1: full mesh. Otherwise node i dials i+1 (a ring, so the
// graph is connected) plus outbound-1 other nodes drawn with a fixed seed.
func peerPlan(n, outbound int) [][]int {
	plan := make([][]int, n)
	if outbound <= 0 || outbound >= n-1 {
		for i := range plan {
			for j := 0; j < n; j++ {
				if j != i {
					plan[i] = append(plan[i], j)
				}
			}
		}
		return plan
	}
	rng := rand.New(rand.NewSource(42))
	for i := range plan {
		seen := map[int]bool{i: true, (i + 1) % n: true}
		plan[i] = []int{(i + 1) % n}
		for len(plan[i]) < outbound {
			if j := rng.Intn(n); !seen[j] {
				seen[j] = true
				plan[i] = append(plan[i], j)
			}
		}
	}
	return plan
}
