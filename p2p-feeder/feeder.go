package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/ethereum/go-ethereum/common"
	"github.com/ethereum/go-ethereum/p2p"
	"github.com/ethereum/go-ethereum/rlp"
)

const rpcTimeout = 10 * time.Second

var (
	ErrExhausted = errors.New("no more blocks to feed")
	ErrNoPeer    = errors.New("node is not connected to the feeder")
)

type HeadSource interface {
	Expect(hash common.Hash) <-chan struct{}
	Forget(hash common.Hash)
	Head(ctx context.Context) (headEvent, error)
}

type FeederConfig struct {
	// Limit caps how many blocks are fed; 0 feeds the whole file.
	Limit int
	// StopAt stops after feeding this block number; 0 disables it.
	StopAt           uint64
	HeadTimeout      time.Duration
	HandshakeTimeout time.Duration
	// HeadPollInterval re-checks the node head directly, in case a newHeads event is lost.
	HeadPollInterval time.Duration
}

type FeedResult struct {
	Index     int     `json:"idx"`
	Number    uint64  `json:"number"`
	Hash      string  `json:"hash"`
	GasUsed   uint64  `json:"gas_used"`
	TxCount   int     `json:"tx_count"`
	ElapsedMs float64 `json:"elapsed_ms"`
}

type session struct {
	peer   *p2p.Peer
	rw     p2p.MsgReadWriter
	remote statusData
	done   chan struct{}
}

// Feeder pushes the blocks of a Chain, one at a time, to the single node peered with it, and
// waits for each one to become the node's head before the next can be fed.
type Feeder struct {
	chain   *Chain
	heads   HeadSource
	headers HeaderLookup
	config  FeederConfig
	log     *slog.Logger

	feedMu sync.Mutex

	mu        sync.Mutex
	session   *session
	connected chan struct{}
	next      int
	fed       int
	failed    error
}

func NewFeeder(chain *Chain, heads HeadSource, headers HeaderLookup, config FeederConfig, log *slog.Logger) *Feeder {
	return &Feeder{
		chain:     chain,
		heads:     heads,
		headers:   headers,
		config:    config,
		log:       log,
		connected: make(chan struct{}),
	}
}

func (f *Feeder) Protocol() p2p.Protocol {
	return p2p.Protocol{
		Name:    protocolName,
		Version: protocolVersion,
		Length:  protocolLength,
		Run:     f.runPeer,
	}
}

// Connected is closed once a node has completed the handshake and the feeder found its head.
func (f *Feeder) Connected() <-chan struct{} {
	return f.connected
}

func (f *Feeder) Err() error {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.failed
}

func (f *Feeder) Fail(err error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.failed == nil {
		f.failed = err
	}
}

type Status struct {
	Connected bool   `json:"connected"`
	Next      uint64 `json:"next_block,omitempty"`
	Fed       int    `json:"fed"`
	Remaining int    `json:"remaining"`
	Error     string `json:"error,omitempty"`
}

func (f *Feeder) Status() Status {
	f.mu.Lock()
	defer f.mu.Unlock()
	status := Status{Fed: f.fed, Remaining: f.remainingLocked()}
	if f.session != nil {
		status.Connected = true
		if f.next < len(f.chain.Blocks) {
			status.Next = f.chain.Blocks[f.next].Number
		}
	}
	if f.failed != nil {
		status.Error = f.failed.Error()
	}
	return status
}

func (f *Feeder) remainingLocked() int {
	remaining := 0
	for i := f.next; i < len(f.chain.Blocks); i++ {
		if f.config.StopAt != 0 && f.chain.Blocks[i].Number > f.config.StopAt {
			break
		}
		remaining++
	}
	if f.config.Limit > 0 {
		remaining = min(remaining, f.config.Limit-f.fed)
	}
	return max(remaining, 0)
}

func (f *Feeder) runPeer(peer *p2p.Peer, rw p2p.MsgReadWriter) error {
	remote, err := handshake(rw, f.config.HandshakeTimeout)
	if err != nil {
		f.log.Warn("Handshake failed", "peer", peer.ID(), "err", err)
		return err
	}
	s := &session{peer: peer, rw: rw, remote: remote, done: make(chan struct{})}
	if err := f.attach(s); err != nil {
		f.log.Error("Rejected peer", "peer", peer.ID(), "err", err)
		return err
	}
	err = f.serve(s)
	f.detach(s)
	f.log.Warn("Peer disconnected", "peer", peer.ID(), "err", err)
	return err
}

// handshake mirrors the node's own status back to it: same network, genesis, head and total
// difficulty, so neither client sees a better chain to sync from the feeder.
func handshake(rw p2p.MsgReadWriter, timeout time.Duration) (statusData, error) {
	type readResult struct {
		status statusData
		err    error
	}
	result := make(chan readResult, 1)
	go func() {
		msg, err := rw.ReadMsg()
		if err != nil {
			result <- readResult{err: err}
			return
		}
		defer msg.Discard()
		if msg.Code != statusMsg {
			result <- readResult{err: fmt.Errorf("first message has code %#x, want status", msg.Code)}
			return
		}
		var status statusData
		if err := msg.Decode(&status); err != nil {
			result <- readResult{err: fmt.Errorf("decode status: %w", err)}
			return
		}
		result <- readResult{status: status}
	}()

	var remote statusData
	select {
	case r := <-result:
		if r.err != nil {
			return statusData{}, r.err
		}
		remote = r.status
	case <-time.After(timeout):
		return statusData{}, errors.New("timed out waiting for the node's status")
	}
	if remote.ProtocolVersion != protocolVersion {
		return statusData{}, fmt.Errorf("node speaks eth/%d, want eth/%d", remote.ProtocolVersion, protocolVersion)
	}
	reply := statusData{
		ProtocolVersion: protocolVersion,
		NetworkID:       remote.NetworkID,
		TD:              remote.TD,
		Head:            remote.Head,
		Genesis:         remote.Genesis,
	}
	if err := p2p.Send(rw, statusMsg, &reply); err != nil {
		return statusData{}, fmt.Errorf("send status: %w", err)
	}
	return remote, nil
}

func (f *Feeder) attach(s *session) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.session != nil {
		return errors.New("feeder already serves a node")
	}
	headIndex, ok := f.chain.IndexOf(s.remote.Head)
	if !ok {
		err := fmt.Errorf("node head %s is not in the blocks file (blocks %d-%d)", s.remote.Head,
			f.chain.Blocks[0].Number, f.chain.Blocks[len(f.chain.Blocks)-1].Number)
		if f.failed == nil {
			f.failed = err
		}
		return err
	}
	f.session = s
	f.next = headIndex + 1
	f.log.Info("Node connected", "peer", s.peer.ID(), "head", f.chain.Blocks[headIndex].Number,
		"hash", s.remote.Head, "td", s.remote.TD, "network", s.remote.NetworkID)
	select {
	case <-f.connected:
	default:
		close(f.connected)
	}
	return nil
}

func (f *Feeder) detach(s *session) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.session == s {
		f.session = nil
	}
	close(s.done)
}

func (f *Feeder) serve(s *session) error {
	for {
		msg, err := s.rw.ReadMsg()
		if err != nil {
			return err
		}
		err = f.handle(s, msg)
		msg.Discard()
		if err != nil {
			return err
		}
	}
}

// handle answers the node's data requests from the blocks file and drops everything else:
// transactions, block announcements and XDPoS votes, timeouts and sync info.
func (f *Feeder) handle(s *session, msg p2p.Msg) error {
	switch msg.Code {
	case getBlockHeadersMsg:
		var query getBlockHeadersData
		if err := msg.Decode(&query); err != nil {
			return fmt.Errorf("decode GetBlockHeaders: %w", err)
		}
		headers := f.chain.answerHeaders(query, f.headers)
		f.log.Debug("Served headers", "origin", query.Origin, "amount", query.Amount, "served", len(headers))
		return p2p.Send(s.rw, blockHeadersMsg, headers)
	case getBlockBodiesMsg:
		var hashes []common.Hash
		if err := msg.Decode(&hashes); err != nil {
			return fmt.Errorf("decode GetBlockBodies: %w", err)
		}
		return p2p.Send(s.rw, blockBodiesMsg, f.chain.answerBodies(hashes))
	case getReceiptsMsg:
		return p2p.Send(s.rw, receiptsMsg, []rlp.RawValue{})
	case getNodeDataMsg:
		return p2p.Send(s.rw, nodeDataMsg, []rlp.RawValue{})
	case statusMsg:
		return errors.New("unexpected second status message")
	default:
		return nil
	}
}

// FeedNext pushes the next block and blocks until the node reports it as head.
func (f *Feeder) FeedNext(ctx context.Context) (FeedResult, error) {
	f.feedMu.Lock()
	defer f.feedMu.Unlock()

	f.mu.Lock()
	if f.failed != nil {
		err := f.failed
		f.mu.Unlock()
		return FeedResult{}, err
	}
	s := f.session
	if s == nil {
		f.mu.Unlock()
		return FeedResult{}, ErrNoPeer
	}
	if f.remainingLocked() == 0 {
		f.mu.Unlock()
		return FeedResult{}, ErrExhausted
	}
	index := f.fed
	block := f.chain.Blocks[f.next]
	f.mu.Unlock()

	imported := f.heads.Expect(block.Hash)
	defer f.heads.Forget(block.Hash)

	start := time.Now()
	if err := p2p.Send(s.rw, newBlockMsg, &newBlockData{Block: block.Raw, TD: block.TD}); err != nil {
		err = fmt.Errorf("send block %d: %w", block.Number, err)
		f.Fail(err)
		return FeedResult{}, err
	}
	if err := f.awaitHead(ctx, s, block, imported); err != nil {
		f.Fail(err)
		return FeedResult{}, err
	}
	elapsed := time.Since(start)

	f.mu.Lock()
	f.next++
	f.fed++
	f.mu.Unlock()

	f.log.Debug("Block imported", "number", block.Number, "elapsed", elapsed)
	return FeedResult{
		Index:     index,
		Number:    block.Number,
		Hash:      block.Hash.Hex(),
		GasUsed:   block.GasUsed,
		TxCount:   block.TxCount,
		ElapsedMs: float64(elapsed.Microseconds()) / 1000,
	}, nil
}

func (f *Feeder) awaitHead(ctx context.Context, s *session, block *Block, imported <-chan struct{}) error {
	timeout := time.NewTimer(f.config.HeadTimeout)
	defer timeout.Stop()
	poll := time.NewTicker(f.config.HeadPollInterval)
	defer poll.Stop()
	for {
		select {
		case <-imported:
			return nil
		case <-s.done:
			return fmt.Errorf("node disconnected while importing block %d (%s); it most likely rejected the block, check its logs", block.Number, block.Hash)
		case <-poll.C:
			pollCtx, cancel := context.WithTimeout(ctx, rpcTimeout)
			head, err := f.heads.Head(pollCtx)
			cancel()
			if err == nil && head.Hash == block.Hash {
				return nil
			}
		case <-timeout.C:
			return fmt.Errorf("block %d (%s) did not become head within %s", block.Number, block.Hash, f.config.HeadTimeout)
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}
