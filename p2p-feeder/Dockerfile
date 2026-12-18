FROM golang:1.25.4-alpine3.22 AS builder

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /p2p-feeder .

FROM alpine:3.22

COPY --from=builder /p2p-feeder /usr/local/bin/p2p-feeder

EXPOSE 8080 30303

ENTRYPOINT ["/usr/local/bin/p2p-feeder"]
