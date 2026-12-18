package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"math/big"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/ethereum/go-ethereum/common"
	"github.com/ethereum/go-ethereum/common/hexutil"
	"github.com/ethereum/go-ethereum/crypto"
	"github.com/ethereum/go-ethereum/p2p"
	"github.com/ethereum/go-ethereum/p2p/enode"
	"github.com/ethereum/go-ethereum/rlp"
)

// xdcHeader mirrors XDPoSChain's header layout, including the XDPoS-specific trailing fields, so
// the tests exercise headers that do not decode as Ethereum headers.
type xdcHeader struct {
	ParentHash  common.Hash
	UncleHash   common.Hash
	Coinbase    common.Address
	Root        common.Hash
	TxHash      common.Hash
	ReceiptHash common.Hash
	Bloom       [256]byte
	Difficulty  *big.Int
	Number      *big.Int
	GasLimit    uint64
	GasUsed     uint64
	Time        *big.Int
	Extra       []byte
	MixDigest   common.Hash
	Nonce       [8]byte
	Validators  []byte
	Validator   []byte
	Penalties   []byte
}

type xdcBlock struct {
	Header *xdcHeader
	Txs    []rlp.RawValue
	Uncles []rlp.RawValue
}

func makeRecords(t *testing.T, first uint64, count int) []blockRecord {
	t.Helper()
	records := make([]blockRecord, 0, count)
	parent := common.HexToHash("0x01")
	for i := range count {
		number := first + uint64(i)
		header := &xdcHeader{
			ParentHash: parent,
			Difficulty: big.NewInt(1),
			Number:     new(big.Int).SetUint64(number),
			GasLimit:   420_000_000,
			GasUsed:    uint64(i) * 21_000,
			Time:       big.NewInt(int64(1_700_000_000 + 2*i)),
			Extra:      []byte{0x02, byte(i)},
			Validator:  bytes.Repeat([]byte{0xaa}, 65),
		}
		tx, err := rlp.EncodeToBytes([]byte{byte(i)})
		if err != nil {
			t.Fatal(err)
		}
		raw, err := rlp.EncodeToBytes(&xdcBlock{Header: header, Txs: []rlp.RawValue{tx}, Uncles: []rlp.RawValue{}})
		if err != nil {
			t.Fatal(err)
		}
		headerRLP, err := rlp.EncodeToBytes(header)
		if err != nil {
			t.Fatal(err)
		}
		hash := crypto.Keccak256Hash(headerRLP)
		records = append(records, blockRecord{
			Number:          number,
			Hash:            hash,
			TotalDifficulty: (*hexutil.Big)(new(big.Int).SetUint64(1000 + number)),
			GasUsed:         header.GasUsed,
			TxCount:         1,
			RLP:             raw,
		})
		parent = hash
	}
	return records
}

func encodeRecords(t *testing.T, records []blockRecord) string {
	t.Helper()
	var buf strings.Builder
	for _, record := range records {
		line, err := json.Marshal(record)
		if err != nil {
			t.Fatal(err)
		}
		buf.Write(line)
		buf.WriteByte('\n')
	}
	return buf.String()
}

func makeChain(t *testing.T, first uint64, count int) *Chain {
	t.Helper()
	chain, err := ReadChain(strings.NewReader(encodeRecords(t, makeRecords(t, first, count))))
	if err != nil {
		t.Fatal(err)
	}
	return chain
}

func TestReadChainSplitsXdcBlocks(t *testing.T) {
	records := makeRecords(t, 100, 3)
	chain, err := ReadChain(strings.NewReader(encodeRecords(t, records)))
	if err != nil {
		t.Fatal(err)
	}

	block := chain.Blocks[1]
	if block.Number != 101 || block.ParentHash != chain.Blocks[0].Hash {
		t.Fatalf("unexpected block %d with parent %s", block.Number, block.ParentHash)
	}
	if crypto.Keccak256Hash(block.Header) != block.Hash {
		t.Fatal("header bytes do not hash to the block hash")
	}
	if !bytes.Equal(block.Raw, records[1].RLP) {
		t.Fatal("pushed block bytes differ from the source block")
	}
	var body struct {
		Txs    []rlp.RawValue
		Uncles []rlp.RawValue
	}
	if err := rlp.DecodeBytes(block.Body, &body); err != nil {
		t.Fatalf("body is not [txs, uncles]: %v", err)
	}
	if len(body.Txs) != 1 || len(body.Uncles) != 0 {
		t.Fatalf("unexpected body %+v", body)
	}
}

func TestReadChainRejectsCorruptData(t *testing.T) {
	cases := map[string]func([]blockRecord){
		"hash mismatch": func(r []blockRecord) { r[1].Hash = common.HexToHash("0xdead") },
		"gap":           func(r []blockRecord) { r[2] = r[1] },
		"missing td":    func(r []blockRecord) { r[0].TotalDifficulty = nil },
		"truncated rlp": func(r []blockRecord) { r[0].RLP = r[0].RLP[:len(r[0].RLP)-1] },
	}
	for name, corrupt := range cases {
		t.Run(name, func(t *testing.T) {
			records := makeRecords(t, 10, 3)
			corrupt(records)
			if _, err := ReadChain(strings.NewReader(encodeRecords(t, records))); err == nil {
				t.Fatal("corrupt blocks file was accepted")
			}
		})
	}
	if _, err := ReadChain(strings.NewReader("\n")); err == nil {
		t.Fatal("empty blocks file was accepted")
	}
}

func TestAnswerHeaders(t *testing.T) {
	chain := makeChain(t, 50, 10)
	hashOf := func(number uint64) common.Hash { return chain.ByNumber(number).Hash }
	numbers := func(headers []rlp.RawValue) []uint64 {
		var out []uint64
		for _, header := range headers {
			out = append(out, chain.ByHash(crypto.Keccak256Hash(header)).Number)
		}
		return out
	}
	fallbackHeader := rlp.RawValue{0xc0}
	fallback := func(origin hashOrNumber) rlp.RawValue {
		if origin.Number == 7 {
			return fallbackHeader
		}
		return nil
	}

	cases := []struct {
		name  string
		query getBlockHeadersData
		want  []uint64
	}{
		{"by hash", getBlockHeadersData{Origin: hashOrNumber{Hash: hashOf(52)}, Amount: 3}, []uint64{52, 53, 54}},
		{"by number with skip", getBlockHeadersData{Origin: hashOrNumber{Number: 50}, Amount: 3, Skip: 2}, []uint64{50, 53, 56}},
		{"reverse", getBlockHeadersData{Origin: hashOrNumber{Number: 52}, Amount: 5, Reverse: true}, []uint64{52, 51, 50}},
		{"past the end", getBlockHeadersData{Origin: hashOrNumber{Number: 58}, Amount: 5}, []uint64{58, 59}},
		{"unknown", getBlockHeadersData{Origin: hashOrNumber{Number: 1000}, Amount: 1}, nil},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := numbers(chain.answerHeaders(tc.query, fallback))
			if !equalNumbers(got, tc.want) {
				t.Fatalf("got %v, want %v", got, tc.want)
			}
		})
	}

	got := chain.answerHeaders(getBlockHeadersData{Origin: hashOrNumber{Number: 7}, Amount: 1}, fallback)
	if len(got) != 1 || !bytes.Equal(got[0], fallbackHeader) {
		t.Fatalf("fallback header not served: %v", got)
	}
}

func TestHashOrNumberRoundTrip(t *testing.T) {
	for _, origin := range []hashOrNumber{{Hash: common.HexToHash("0xbeef")}, {Number: 109_000_000}} {
		encoded, err := rlp.EncodeToBytes(&getBlockHeadersData{Origin: origin, Amount: 1})
		if err != nil {
			t.Fatal(err)
		}
		var decoded getBlockHeadersData
		if err := rlp.DecodeBytes(encoded, &decoded); err != nil {
			t.Fatal(err)
		}
		if decoded.Origin != origin {
			t.Fatalf("got %+v, want %+v", decoded.Origin, origin)
		}
	}
}

func equalNumbers(a, b []uint64) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// fakeNode plays the node side of the eth/100 session: it sends its status first, imports every
// NewBlock whose parent is its head, and records what it receives.
type fakeNode struct {
	t     *testing.T
	chain *Chain
	rw    p2p.MsgReadWriter

	mu        sync.Mutex
	head      *Block
	waiters   map[common.Hash]chan struct{}
	tds       []*big.Int
	headers   []rlp.RawValue
	reject    uint64
	importErr chan error
}

func newFakeNode(t *testing.T, chain *Chain, head *Block) *fakeNode {
	return &fakeNode{t: t, chain: chain, head: head, waiters: map[common.Hash]chan struct{}{}, importErr: make(chan error, 1)}
}

func (n *fakeNode) Expect(hash common.Hash) <-chan struct{} {
	n.mu.Lock()
	defer n.mu.Unlock()
	ch := make(chan struct{})
	n.waiters[hash] = ch
	return ch
}

func (n *fakeNode) Forget(hash common.Hash) {
	n.mu.Lock()
	defer n.mu.Unlock()
	delete(n.waiters, hash)
}

func (n *fakeNode) Head(context.Context) (headEvent, error) {
	n.mu.Lock()
	defer n.mu.Unlock()
	return headEvent{Number: hexutil.Uint64(n.head.Number), Hash: n.head.Hash}, nil
}

func (n *fakeNode) run(rw p2p.MsgReadWriter) error {
	n.rw = rw
	status := &statusData{ProtocolVersion: protocolVersion, NetworkID: 50, TD: n.head.TD, Head: n.head.Hash, Genesis: common.HexToHash("0x4a9d")}
	if err := p2p.Send(rw, statusMsg, status); err != nil {
		return err
	}
	msg, err := rw.ReadMsg()
	if err != nil {
		return err
	}
	var reply statusData
	if err := msg.Decode(&reply); err != nil {
		return err
	}
	if reply.TD.Cmp(status.TD) != 0 || reply.Head != status.Head || reply.Genesis != status.Genesis || reply.NetworkID != 50 {
		return errors.New("feeder did not mirror the node status")
	}
	// MsgPipe writes block until read, so unsolicited traffic goes out concurrently with the
	// read loop, as it would over a buffered TCP connection.
	go func() {
		_ = p2p.Send(rw, getBlockHeadersMsg, &getBlockHeadersData{Origin: hashOrNumber{Hash: status.Head}, Amount: 1})
		// XDPoS consensus traffic the feeder must drain without replying.
		_ = p2p.Send(rw, 0xe0, []byte{1, 2, 3})
	}()
	for {
		msg, err := rw.ReadMsg()
		if err != nil {
			return err
		}
		switch msg.Code {
		case blockHeadersMsg:
			var headers []rlp.RawValue
			if err := msg.Decode(&headers); err != nil {
				return err
			}
			n.mu.Lock()
			n.headers = append(n.headers, headers...)
			n.mu.Unlock()
		case newBlockMsg:
			var data newBlockData
			if err := msg.Decode(&data); err != nil {
				return err
			}
			if err := n.importBlock(data); err != nil {
				return err
			}
		default:
			return errors.New("unexpected message from feeder")
		}
	}
}

func (n *fakeNode) importBlock(data newBlockData) error {
	header, _, err := splitBlock(data.Block)
	if err != nil {
		return err
	}
	block := n.chain.ByHash(crypto.Keccak256Hash(header))
	n.mu.Lock()
	defer n.mu.Unlock()
	if block == nil || block.ParentHash != n.head.Hash {
		return errors.New("block does not extend the head")
	}
	if block.Number == n.reject {
		return errors.New("invalid block")
	}
	n.tds = append(n.tds, data.TD)
	n.head = block
	if ch, ok := n.waiters[block.Hash]; ok {
		close(ch)
		delete(n.waiters, block.Hash)
	}
	return nil
}

func startSession(t *testing.T, feeder *Feeder, node *fakeNode) (nodeErr chan error) {
	t.Helper()
	feederRW, nodeRW := p2p.MsgPipe()
	t.Cleanup(func() { feederRW.Close() })
	key, err := crypto.GenerateKey()
	if err != nil {
		t.Fatal(err)
	}
	peer := p2p.NewPeer(enode.PubkeyToIDV4(&key.PublicKey), "node", nil)
	go feeder.runPeer(peer, feederRW)
	nodeErr = make(chan error, 1)
	go func() { nodeErr <- node.run(nodeRW); nodeRW.Close() }()
	select {
	case <-feeder.Connected():
	case err := <-nodeErr:
		t.Fatalf("node session ended during handshake: %v", err)
	case <-time.After(5 * time.Second):
		t.Fatal("feeder never connected")
	}
	return nodeErr
}

func testConfig() FeederConfig {
	return FeederConfig{HeadTimeout: 5 * time.Second, HandshakeTimeout: 5 * time.Second, HeadPollInterval: time.Hour}
}

func quietLog() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func TestFeederFeedsFromNodeHeadUntilExhausted(t *testing.T) {
	chain := makeChain(t, 200, 6)
	node := newFakeNode(t, chain, chain.Blocks[1])
	config := testConfig()
	config.Limit = 3
	feeder := NewFeeder(chain, node, nil, config, quietLog())
	startSession(t, feeder, node)

	for i, want := range []uint64{202, 203, 204} {
		result, err := feeder.FeedNext(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		if result.Index != i || result.Number != want || result.Hash != chain.ByNumber(want).Hash.Hex() || result.GasUsed != chain.ByNumber(want).GasUsed {
			t.Fatalf("unexpected result %+v", result)
		}
	}
	if _, err := feeder.FeedNext(context.Background()); !errors.Is(err, ErrExhausted) {
		t.Fatalf("got %v, want ErrExhausted", err)
	}

	deadline := time.Now().Add(5 * time.Second)
	for {
		node.mu.Lock()
		served := len(node.headers)
		node.mu.Unlock()
		if served > 0 || time.Now().After(deadline) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	node.mu.Lock()
	defer node.mu.Unlock()
	if node.head.Number != 204 {
		t.Fatalf("node head is %d", node.head.Number)
	}
	for i, td := range node.tds {
		if td.Cmp(chain.ByNumber(202+uint64(i)).TD) != 0 {
			t.Fatalf("block %d sent with TD %s", 202+i, td)
		}
	}
	if len(node.headers) != 1 || crypto.Keccak256Hash(node.headers[0]) != chain.Blocks[1].Hash {
		t.Fatal("feeder did not serve the node's head header")
	}
}

func TestFeederStopsAtBlock(t *testing.T) {
	chain := makeChain(t, 10, 6)
	node := newFakeNode(t, chain, chain.Blocks[0])
	config := testConfig()
	config.StopAt = 12
	feeder := NewFeeder(chain, node, nil, config, quietLog())
	startSession(t, feeder, node)

	fed := 0
	for {
		_, err := feeder.FeedNext(context.Background())
		if errors.Is(err, ErrExhausted) {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		fed++
	}
	if fed != 2 {
		t.Fatalf("fed %d blocks, want 2", fed)
	}
}

func TestFeederFailsWhenNodeDropsPeer(t *testing.T) {
	chain := makeChain(t, 10, 4)
	node := newFakeNode(t, chain, chain.Blocks[0])
	node.reject = 12
	feeder := NewFeeder(chain, node, nil, testConfig(), quietLog())
	startSession(t, feeder, node)

	if _, err := feeder.FeedNext(context.Background()); err != nil {
		t.Fatal(err)
	}
	if _, err := feeder.FeedNext(context.Background()); err == nil || !strings.Contains(err.Error(), "block 12") {
		t.Fatalf("rejected block did not fail the feed: %v", err)
	}
	if _, err := feeder.FeedNext(context.Background()); err == nil || errors.Is(err, ErrExhausted) {
		t.Fatalf("failure was not sticky: %v", err)
	}
}

func TestFeederRejectsNodeHeadOutsideBlocksFile(t *testing.T) {
	chain := makeChain(t, 10, 3)
	other := makeChain(t, 500, 1)
	node := newFakeNode(t, chain, other.Blocks[0])
	feeder := NewFeeder(chain, node, nil, testConfig(), quietLog())

	feederRW, nodeRW := p2p.MsgPipe()
	defer feederRW.Close()
	go node.run(nodeRW)
	key, _ := crypto.GenerateKey()
	err := feeder.runPeer(p2p.NewPeer(enode.PubkeyToIDV4(&key.PublicKey), "node", nil), feederRW)
	if err == nil || !strings.Contains(err.Error(), "not in the blocks file") {
		t.Fatalf("got %v", err)
	}
	if feeder.Err() == nil {
		t.Fatal("misaligned node head did not fail the feeder")
	}
}

func TestHTTPHandler(t *testing.T) {
	chain := makeChain(t, 10, 3)
	node := newFakeNode(t, chain, chain.Blocks[0])
	feeder := NewFeeder(chain, node, nil, testConfig(), quietLog())
	server := httptest.NewServer(NewHandler(feeder, "enode://feeder"))
	defer server.Close()

	if resp := get(t, server.URL+"/ready"); resp.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("ready before peering: %d", resp.StatusCode)
	}
	startSession(t, feeder, node)
	if resp := get(t, server.URL+"/ready"); resp.StatusCode != http.StatusOK {
		t.Fatalf("ready after peering: %d", resp.StatusCode)
	}

	for _, want := range []uint64{11, 12} {
		resp, err := http.Post(server.URL+"/next", "", nil)
		if err != nil {
			t.Fatal(err)
		}
		var result FeedResult
		if err := json.NewDecoder(resp.Body).Decode(&result); err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK || result.Number != want {
			t.Fatalf("POST /next: %d %+v", resp.StatusCode, result)
		}
	}
	resp, err := http.Post(server.URL+"/next", "", nil)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("exhausted feed returned %d", resp.StatusCode)
	}
}

func get(t *testing.T, url string) *http.Response {
	t.Helper()
	resp, err := http.Get(url)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	return resp
}
