package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/big"
	"os"

	"github.com/ethereum/go-ethereum/common"
	"github.com/ethereum/go-ethereum/common/hexutil"
	"github.com/ethereum/go-ethereum/crypto"
	"github.com/ethereum/go-ethereum/rlp"
)

// blockRecord is one line of the blocks file written by `expb generate-blocks`.
type blockRecord struct {
	Number          uint64        `json:"number"`
	Hash            common.Hash   `json:"hash"`
	TotalDifficulty *hexutil.Big  `json:"totalDifficulty"`
	GasUsed         uint64        `json:"gasUsed"`
	TxCount         int           `json:"txCount"`
	RLP             hexutil.Bytes `json:"rlp"`
}

type Block struct {
	Number     uint64
	Hash       common.Hash
	ParentHash common.Hash
	TD         *big.Int
	GasUsed    uint64
	TxCount    int
	Raw        rlp.RawValue
	Header     rlp.RawValue
	// Body is the RLP list of every block field after the header, as eth/63 BlockBodies carries it.
	Body rlp.RawValue
}

// Chain is a contiguous run of real blocks, indexed for serving header and body requests.
type Chain struct {
	Blocks   []*Block
	byHash   map[common.Hash]int
	byNumber map[uint64]int
}

func newBlock(rec blockRecord) (*Block, error) {
	if rec.TotalDifficulty == nil {
		return nil, fmt.Errorf("block %d: missing totalDifficulty", rec.Number)
	}
	header, body, err := splitBlock(rec.RLP)
	if err != nil {
		return nil, fmt.Errorf("block %d: %w", rec.Number, err)
	}
	// XDC headers hash like Ethereum ones (keccak of the full header RLP); a mismatch means the
	// source node re-encoded the block differently from what the network signed.
	if hash := crypto.Keccak256Hash(header); hash != rec.Hash {
		return nil, fmt.Errorf("block %d: header hashes to %s, record says %s", rec.Number, hash, rec.Hash)
	}
	parent, err := headerParentHash(header)
	if err != nil {
		return nil, fmt.Errorf("block %d: %w", rec.Number, err)
	}
	return &Block{
		Number:     rec.Number,
		Hash:       rec.Hash,
		ParentHash: parent,
		TD:         rec.TotalDifficulty.ToInt(),
		GasUsed:    rec.GasUsed,
		TxCount:    rec.TxCount,
		Raw:        rlp.RawValue(rec.RLP),
		Header:     header,
		Body:       body,
	}, nil
}

func splitBlock(raw []byte) (header rlp.RawValue, body rlp.RawValue, err error) {
	content, rest, err := rlp.SplitList(raw)
	if err != nil {
		return nil, nil, fmt.Errorf("block is not an RLP list: %w", err)
	}
	if len(rest) != 0 {
		return nil, nil, errors.New("trailing bytes after block RLP")
	}
	kind, _, afterHeader, err := rlp.Split(content)
	if err != nil {
		return nil, nil, fmt.Errorf("invalid header RLP: %w", err)
	}
	if kind != rlp.List {
		return nil, nil, errors.New("block header is not an RLP list")
	}
	header = rlp.RawValue(content[:len(content)-len(afterHeader)])

	var fields []rlp.RawValue
	for remaining := afterHeader; len(remaining) > 0; {
		_, _, next, err := rlp.Split(remaining)
		if err != nil {
			return nil, nil, fmt.Errorf("invalid block body RLP: %w", err)
		}
		fields = append(fields, rlp.RawValue(remaining[:len(remaining)-len(next)]))
		remaining = next
	}
	encoded, err := rlp.EncodeToBytes(fields)
	if err != nil {
		return nil, nil, err
	}
	return header, encoded, nil
}

func headerParentHash(header []byte) (common.Hash, error) {
	content, _, err := rlp.SplitList(header)
	if err != nil {
		return common.Hash{}, fmt.Errorf("invalid header RLP: %w", err)
	}
	parent, _, err := rlp.SplitString(content)
	if err != nil || len(parent) != common.HashLength {
		return common.Hash{}, errors.New("header does not start with a parent hash")
	}
	return common.BytesToHash(parent), nil
}

func NewChain(blocks []*Block) (*Chain, error) {
	if len(blocks) == 0 {
		return nil, errors.New("blocks file is empty")
	}
	chain := &Chain{
		Blocks:   blocks,
		byHash:   make(map[common.Hash]int, len(blocks)),
		byNumber: make(map[uint64]int, len(blocks)),
	}
	for i, block := range blocks {
		if i > 0 {
			prev := blocks[i-1]
			if block.Number != prev.Number+1 || block.ParentHash != prev.Hash {
				return nil, fmt.Errorf("block %d (%s) does not extend block %d (%s)", block.Number, block.Hash, prev.Number, prev.Hash)
			}
		}
		chain.byHash[block.Hash] = i
		chain.byNumber[block.Number] = i
	}
	return chain, nil
}

func LoadChain(path string) (*Chain, error) {
	file, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer file.Close()
	return ReadChain(file)
}

func ReadChain(r io.Reader) (*Chain, error) {
	reader := bufio.NewReaderSize(r, 1<<20)
	var blocks []*Block
	for line := 1; ; line++ {
		data, err := reader.ReadBytes('\n')
		if len(data) > 0 && len(bytes.TrimSpace(data)) > 0 {
			var rec blockRecord
			if jsonErr := json.Unmarshal(data, &rec); jsonErr != nil {
				return nil, fmt.Errorf("line %d: %w", line, jsonErr)
			}
			block, blockErr := newBlock(rec)
			if blockErr != nil {
				return nil, fmt.Errorf("line %d: %w", line, blockErr)
			}
			blocks = append(blocks, block)
		}
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, err
		}
	}
	return NewChain(blocks)
}

func (c *Chain) IndexOf(hash common.Hash) (int, bool) {
	i, ok := c.byHash[hash]
	return i, ok
}

func (c *Chain) ByHash(hash common.Hash) *Block {
	if i, ok := c.byHash[hash]; ok {
		return c.Blocks[i]
	}
	return nil
}

func (c *Chain) ByNumber(number uint64) *Block {
	if i, ok := c.byNumber[number]; ok {
		return c.Blocks[i]
	}
	return nil
}
