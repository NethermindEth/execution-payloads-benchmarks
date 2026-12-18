package main

import (
	"fmt"
	"io"
	"math/big"

	"github.com/ethereum/go-ethereum/common"
	"github.com/ethereum/go-ethereum/rlp"
)

// XDC's eth/100 ("xdpos2") is eth/63 without request ids or ForkId, plus consensus messages
// at 0xe0-0xe2 that the feeder never needs to send.
const (
	protocolName    = "eth"
	protocolVersion = 100
	protocolLength  = 227

	statusMsg          = 0x00
	getBlockHeadersMsg = 0x03
	blockHeadersMsg    = 0x04
	getBlockBodiesMsg  = 0x05
	blockBodiesMsg     = 0x06
	newBlockMsg        = 0x07
	getNodeDataMsg     = 0x0d
	nodeDataMsg        = 0x0e
	getReceiptsMsg     = 0x0f
	receiptsMsg        = 0x10

	maxHeadersServe = 1024
	maxBodiesServe  = 128
)

type statusData struct {
	ProtocolVersion uint32
	NetworkID       uint64
	TD              *big.Int
	Head            common.Hash
	Genesis         common.Hash
	Rest            []rlp.RawValue `rlp:"tail"`
}

type newBlockData struct {
	Block rlp.RawValue
	TD    *big.Int
}

type hashOrNumber struct {
	Hash   common.Hash
	Number uint64
}

func (hn *hashOrNumber) EncodeRLP(w io.Writer) error {
	if hn.Hash != (common.Hash{}) {
		return rlp.Encode(w, hn.Hash)
	}
	return rlp.Encode(w, hn.Number)
}

func (hn *hashOrNumber) DecodeRLP(s *rlp.Stream) error {
	_, size, err := s.Kind()
	switch {
	case err != nil:
		return err
	case size == common.HashLength:
		hn.Number = 0
		return s.Decode(&hn.Hash)
	case size <= 8:
		hn.Hash = common.Hash{}
		return s.Decode(&hn.Number)
	default:
		return fmt.Errorf("invalid header query origin of %d bytes", size)
	}
}

type getBlockHeadersData struct {
	Origin  hashOrNumber
	Amount  uint64
	Skip    uint64
	Reverse bool
}

// HeaderLookup resolves headers the feeder's own chain does not hold, such as a node head that
// precedes the blocks file. It returns nil when the header is unknown.
type HeaderLookup func(origin hashOrNumber) rlp.RawValue

func (c *Chain) answerHeaders(query getBlockHeadersData, fallback HeaderLookup) []rlp.RawValue {
	amount := min(query.Amount, maxHeadersServe)
	if amount == 0 {
		return []rlp.RawValue{}
	}

	var start *Block
	if query.Origin.Hash != (common.Hash{}) {
		start = c.ByHash(query.Origin.Hash)
	} else {
		start = c.ByNumber(query.Origin.Number)
	}
	if start == nil {
		if fallback == nil {
			return []rlp.RawValue{}
		}
		if header := fallback(query.Origin); header != nil {
			return []rlp.RawValue{header}
		}
		return []rlp.RawValue{}
	}

	headers := make([]rlp.RawValue, 0, amount)
	step := query.Skip + 1
	for number := start.Number; uint64(len(headers)) < amount; {
		block := c.ByNumber(number)
		if block == nil {
			break
		}
		headers = append(headers, block.Header)
		if query.Reverse {
			if number < step {
				break
			}
			number -= step
		} else {
			number += step
		}
	}
	return headers
}

func (c *Chain) answerBodies(hashes []common.Hash) []rlp.RawValue {
	bodies := make([]rlp.RawValue, 0, min(len(hashes), maxBodiesServe))
	for _, hash := range hashes {
		if len(bodies) == maxBodiesServe {
			break
		}
		if block := c.ByHash(hash); block != nil {
			bodies = append(bodies, block.Body)
		}
	}
	return bodies
}
