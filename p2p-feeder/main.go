// Command p2p-feeder replays real blocks into an isolated execution client over devp2p, for
// chains without an Engine API (XDC). See README.md.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/ethereum/go-ethereum/crypto"
	"github.com/ethereum/go-ethereum/p2p"
	"github.com/ethereum/go-ethereum/p2p/enode"
)

type options struct {
	mode             string
	blocksFile       string
	client           string
	rpcURL           string
	wsURL            string
	p2pPort          int
	advertiseIP      string
	httpAddr         string
	limit            int
	stopAt           uint64
	headTimeout      time.Duration
	connectTimeout   time.Duration
	handshakeTimeout time.Duration
	pollInterval     time.Duration
	logLevel         string
}

func parseOptions(args []string) (options, error) {
	var o options
	fs := flag.NewFlagSet("p2p-feeder", flag.ContinueOnError)
	fs.StringVar(&o.mode, "mode", "serve", "serve: feed one block per POST /next; send: feed every block and exit")
	fs.StringVar(&o.blocksFile, "blocks", "", "blocks file (JSONL) written by expb generate-blocks")
	fs.StringVar(&o.client, "client", "", "node implementation: nethermind or xdposchain")
	fs.StringVar(&o.rpcURL, "rpc-url", "", "node JSON-RPC HTTP URL (needs the admin namespace)")
	fs.StringVar(&o.wsURL, "ws-url", "", "node JSON-RPC WebSocket URL, for newHeads")
	// Not 30303: on host networking that is usually the node's own p2p port.
	fs.IntVar(&o.p2pPort, "p2p-port", 30313, "TCP port the feeder listens on for the node")
	fs.StringVar(&o.advertiseIP, "advertise-ip", "", "IP the node dials the feeder at (default: the local address that routes to the node RPC)")
	fs.StringVar(&o.httpAddr, "http-addr", ":8080", "listen address of the HTTP API in serve mode")
	fs.IntVar(&o.limit, "limit", 0, "maximum blocks to feed (0: all)")
	fs.Uint64Var(&o.stopAt, "stop-at", 0, "last block number to feed (0: end of the file)")
	fs.DurationVar(&o.headTimeout, "head-timeout", 10*time.Minute, "maximum time for one block to become head")
	fs.DurationVar(&o.connectTimeout, "connect-timeout", 5*time.Minute, "maximum time for the node to peer with the feeder")
	fs.DurationVar(&o.handshakeTimeout, "handshake-timeout", 10*time.Second, "maximum time for the node's status message")
	fs.DurationVar(&o.pollInterval, "head-poll-interval", time.Second, "interval of direct head checks backing up newHeads")
	fs.StringVar(&o.logLevel, "log-level", "info", "debug, info, warn or error")
	if err := fs.Parse(args); err != nil {
		return o, err
	}
	switch {
	case o.mode != "serve" && o.mode != "send":
		return o, fmt.Errorf("unknown mode %q", o.mode)
	case o.blocksFile == "":
		return o, errors.New("-blocks is required")
	case o.rpcURL == "":
		return o, errors.New("-rpc-url is required")
	case o.wsURL == "":
		return o, errors.New("-ws-url is required")
	}
	return o, nil
}

func main() {
	opts, err := parseOptions(os.Args[1:])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	var level slog.Level
	if err := level.UnmarshalText([]byte(opts.logLevel)); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: level}))

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, opts, log); err != nil {
		log.Error("Feeder failed", "err", err)
		os.Exit(1)
	}
}

func run(ctx context.Context, opts options, log *slog.Logger) error {
	kind, err := ParseClientKind(opts.client)
	if err != nil {
		return err
	}
	chain, err := LoadChain(opts.blocksFile)
	if err != nil {
		return fmt.Errorf("load blocks: %w", err)
	}
	log.Info("Blocks loaded", "first", chain.Blocks[0].Number, "last", chain.Blocks[len(chain.Blocks)-1].Number)

	node, err := DialNode(ctx, kind, opts.rpcURL, opts.wsURL, log)
	if err != nil {
		return err
	}
	defer node.Close()
	if err := node.WatchHeads(ctx); err != nil {
		return err
	}

	feeder := NewFeeder(chain, node, node.RawHeader, FeederConfig{
		Limit:            opts.limit,
		StopAt:           opts.stopAt,
		HeadTimeout:      opts.headTimeout,
		HandshakeTimeout: opts.handshakeTimeout,
		HeadPollInterval: opts.pollInterval,
	}, log)

	key, err := crypto.GenerateKey()
	if err != nil {
		return err
	}
	server := &p2p.Server{Config: p2p.Config{
		PrivateKey:  key,
		Name:        "expb-p2p-feeder",
		MaxPeers:    4,
		NoDiscovery: true,
		NoDial:      true,
		ListenAddr:  fmt.Sprintf(":%d", opts.p2pPort),
		Protocols:   []p2p.Protocol{feeder.Protocol()},
	}}
	if err := server.Start(); err != nil {
		return fmt.Errorf("start p2p server: %w", err)
	}
	defer server.Stop()

	ip, err := advertisedIP(opts.advertiseIP, opts.rpcURL)
	if err != nil {
		return err
	}
	enodeURL := enode.NewV4(&key.PublicKey, ip, opts.p2pPort, 0).URLv4()
	log.Info("Feeder listening", "enode", enodeURL)

	if opts.mode == "serve" {
		return serve(ctx, opts, feeder, node, enodeURL, log)
	}
	return send(ctx, opts, feeder, node, enodeURL, log)
}

func connect(ctx context.Context, opts options, feeder *Feeder, node *Node, enodeURL string) error {
	rpcCtx, cancel := context.WithTimeout(ctx, rpcTimeout)
	err := node.AddPeer(rpcCtx, enodeURL)
	cancel()
	if err != nil {
		return fmt.Errorf("add the feeder as the node's peer: %w", err)
	}
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	deadline := time.After(opts.connectTimeout)
	for {
		select {
		case <-feeder.Connected():
			return nil
		case <-ticker.C:
			if err := feeder.Err(); err != nil {
				return err
			}
		case <-deadline:
			return fmt.Errorf("node did not connect within %s", opts.connectTimeout)
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

func serve(ctx context.Context, opts options, feeder *Feeder, node *Node, enodeURL string, log *slog.Logger) error {
	httpServer := &http.Server{Addr: opts.httpAddr, Handler: NewHandler(feeder, enodeURL)}
	httpErr := make(chan error, 1)
	go func() { httpErr <- httpServer.ListenAndServe() }()
	defer httpServer.Close()
	log.Info("HTTP API listening", "addr", opts.httpAddr)

	go func() {
		if err := connect(ctx, opts, feeder, node, enodeURL); err != nil {
			log.Error("Node did not peer with the feeder", "err", err)
			feeder.Fail(err)
		}
	}()

	select {
	case err := <-httpErr:
		return err
	case <-ctx.Done():
		return nil
	}
}

func send(ctx context.Context, opts options, feeder *Feeder, node *Node, enodeURL string, log *slog.Logger) error {
	if err := connect(ctx, opts, feeder, node, enodeURL); err != nil {
		return err
	}
	start := time.Now()
	lastReport := start
	fed := 0
	for {
		result, err := feeder.FeedNext(ctx)
		if errors.Is(err, ErrExhausted) {
			break
		}
		if err != nil {
			return err
		}
		fed++
		if time.Since(lastReport) >= 10*time.Second {
			log.Info("Feeding blocks", "fed", fed, "head", result.Number, "remaining", feeder.Status().Remaining)
			lastReport = time.Now()
		}
	}
	head, err := node.Head(ctx)
	if err != nil {
		return err
	}
	log.Info("All blocks fed", "fed", fed, "head", uint64(head.Number), "hash", head.Hash, "elapsed", time.Since(start).Round(time.Millisecond))
	return nil
}

// advertisedIP picks the local address on the route to the node, which is the address the node
// can dial back when both share a Docker network or a host.
func advertisedIP(explicit, rpcURL string) (net.IP, error) {
	if explicit != "" {
		ip := net.ParseIP(explicit)
		if ip == nil {
			return nil, fmt.Errorf("invalid -advertise-ip %q", explicit)
		}
		return ip, nil
	}
	u, err := url.Parse(rpcURL)
	if err != nil {
		return nil, err
	}
	port := u.Port()
	if port == "" {
		port = "80"
	}
	conn, err := net.Dial("udp", net.JoinHostPort(u.Hostname(), port))
	if err != nil {
		return nil, fmt.Errorf("find the local address routing to %s: %w", u.Host, err)
	}
	defer conn.Close()
	return conn.LocalAddr().(*net.UDPAddr).IP, nil
}
