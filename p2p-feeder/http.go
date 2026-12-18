package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
)

// NewHandler exposes the feeder to the benchmark driver (k6):
//
//	GET  /ready  200 once the node is peered, 503 while waiting, 500 after a failure
//	GET  /status feed progress
//	POST /next   feeds one block; 200 with a FeedResult, 404 when exhausted, 502 on failure
func NewHandler(f *Feeder, enodeURL string) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /ready", func(w http.ResponseWriter, r *http.Request) {
		status := f.Status()
		switch {
		case status.Error != "":
			writeJSON(w, http.StatusInternalServerError, status)
		case !status.Connected:
			writeJSON(w, http.StatusServiceUnavailable, status)
		default:
			writeJSON(w, http.StatusOK, status)
		}
	})
	mux.HandleFunc("GET /status", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, http.StatusOK, struct {
			Status
			Enode string `json:"enode"`
		}{f.Status(), enodeURL})
	})
	mux.HandleFunc("POST /next", func(w http.ResponseWriter, r *http.Request) {
		// Not the request context: an abandoned request must not leave a block half-fed.
		result, err := f.FeedNext(context.Background())
		switch {
		case errors.Is(err, ErrExhausted):
			writeJSON(w, http.StatusNotFound, map[string]string{"error": err.Error()})
		case err != nil:
			writeJSON(w, http.StatusBadGateway, map[string]string{"error": err.Error()})
		default:
			writeJSON(w, http.StatusOK, result)
		}
	})
	return mux
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}
