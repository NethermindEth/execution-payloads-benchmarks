package main

import (
	"context"
	"fmt"
	"log/slog"
	"strings"
	"sync"

	"github.com/ethereum/go-ethereum/common"
	"github.com/ethereum/go-ethereum/common/hexutil"
	"github.com/ethereum/go-ethereum/rlp"
	"github.com/ethereum/go-ethereum/rpc"
)

type ClientKind string

const (
	ClientNethermind ClientKind = "nethermind"
	ClientXdposchain ClientKind = "xdposchain"
)

func ParseClientKind(value string) (ClientKind, error) {
	switch kind := ClientKind(strings.ToLower(value)); kind {
	case ClientNethermind, ClientXdposchain:
		return kind, nil
	default:
		return "", fmt.Errorf("unsupported client %q (want %s or %s)", value, ClientNethermind, ClientXdposchain)
	}
}

type headEvent struct {
	Number hexutil.Uint64 `json:"number"`
	Hash   common.Hash    `json:"hash"`
}

// Node is the JSON-RPC side of the node under test: peering it with the feeder and observing
// when each pushed block becomes its head.
type Node struct {
	kind ClientKind
	http *rpc.Client
	ws   *rpc.Client
	log  *slog.Logger

	mu      sync.Mutex
	waiters map[common.Hash]chan struct{}
}

func DialNode(ctx context.Context, kind ClientKind, httpURL, wsURL string, log *slog.Logger) (*Node, error) {
	httpClient, err := rpc.DialContext(ctx, httpURL)
	if err != nil {
		return nil, fmt.Errorf("dial node RPC %s: %w", httpURL, err)
	}
	wsClient, err := rpc.DialContext(ctx, wsURL)
	if err != nil {
		httpClient.Close()
		return nil, fmt.Errorf("dial node WebSocket %s: %w", wsURL, err)
	}
	return &Node{
		kind:    kind,
		http:    httpClient,
		ws:      wsClient,
		log:     log,
		waiters: make(map[common.Hash]chan struct{}),
	}, nil
}

func (n *Node) Close() {
	n.ws.Close()
	n.http.Close()
}

// AddPeer makes the node dial the feeder. XDPoSChain's eth handler refuses any peer beyond
// --maxpeers unless it is trusted, so it is trusted there before being added.
func (n *Node) AddPeer(ctx context.Context, enodeURL string) error {
	methods := []string{"admin_addPeer"}
	if n.kind == ClientXdposchain {
		methods = []string{"admin_addTrustedPeer", "admin_addPeer"}
	}
	for _, method := range methods {
		var ok bool
		if err := n.http.CallContext(ctx, &ok, method, enodeURL); err != nil {
			return fmt.Errorf("%s: %w", method, err)
		}
		if !ok {
			return fmt.Errorf("%s returned false", method)
		}
	}
	return nil
}

func (n *Node) Head(ctx context.Context) (headEvent, error) {
	var head *headEvent
	if err := n.http.CallContext(ctx, &head, "eth_getBlockByNumber", "latest", false); err != nil {
		return headEvent{}, err
	}
	if head == nil {
		return headEvent{}, fmt.Errorf("node returned no latest block")
	}
	return *head, nil
}

// RawHeader serves header requests for blocks outside the blocks file. Only Nethermind asks for
// one (its head, right after the handshake) and only Nethermind exposes debug_getRawHeader.
func (n *Node) RawHeader(origin hashOrNumber) rlp.RawValue {
	if n.kind != ClientNethermind {
		return nil
	}
	var param any = hexutil.Uint64(origin.Number)
	if origin.Hash != (common.Hash{}) {
		param = origin.Hash
	}
	ctx, cancel := context.WithTimeout(context.Background(), rpcTimeout)
	defer cancel()
	var raw hexutil.Bytes
	if err := n.http.CallContext(ctx, &raw, "debug_getRawHeader", param); err != nil {
		n.log.Warn("Cannot fetch header outside the blocks file", "origin", origin, "err", err)
		return nil
	}
	return rlp.RawValue(raw)
}

// WatchHeads subscribes to newHeads and releases the waiter registered for each new head.
func (n *Node) WatchHeads(ctx context.Context) error {
	heads := make(chan headEvent, 64)
	sub, err := n.ws.EthSubscribe(ctx, heads, "newHeads")
	if err != nil {
		return fmt.Errorf("subscribe to newHeads: %w", err)
	}
	go func() {
		defer sub.Unsubscribe()
		for {
			select {
			case head := <-heads:
				n.notify(head.Hash)
			case err := <-sub.Err():
				if err != nil {
					n.log.Error("newHeads subscription ended; falling back to polling", "err", err)
				}
				return
			case <-ctx.Done():
				return
			}
		}
	}()
	return nil
}

// Expect registers interest in hash becoming the head. Register before pushing the block so a
// fast import cannot be missed.
func (n *Node) Expect(hash common.Hash) <-chan struct{} {
	n.mu.Lock()
	defer n.mu.Unlock()
	ch, ok := n.waiters[hash]
	if !ok {
		ch = make(chan struct{})
		n.waiters[hash] = ch
	}
	return ch
}

func (n *Node) Forget(hash common.Hash) {
	n.mu.Lock()
	defer n.mu.Unlock()
	delete(n.waiters, hash)
}

func (n *Node) notify(hash common.Hash) {
	n.mu.Lock()
	defer n.mu.Unlock()
	if ch, ok := n.waiters[hash]; ok {
		close(ch)
		delete(n.waiters, hash)
	}
}
