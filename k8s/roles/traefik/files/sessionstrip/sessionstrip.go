// Package sessionstrip removes the cookies whose name starts with Prefix and keeps the rest.
package sessionstrip

import (
	"context"
	"fmt"
	"net/http"
	"strings"
)

// Config is the middleware's configuration.
type Config struct {
	Prefix string `json:"prefix,omitempty"`
}

// CreateConfig returns the empty configuration.
func CreateConfig() *Config { return &Config{} }

type strip struct {
	next   http.Handler
	prefix string
}

// New refuses an empty prefix, which would remove every cookie.
func New(_ context.Context, next http.Handler, config *Config, name string) (http.Handler, error) {
	if config.Prefix == "" {
		return nil, fmt.Errorf("%s: prefix is empty", name)
	}
	return &strip{next: next, prefix: config.Prefix}, nil
}

func (s *strip) ServeHTTP(rw http.ResponseWriter, req *http.Request) {
	lines := req.Header["Cookie"]
	if len(lines) > 0 {
		kept := make([]string, 0, len(lines))
		for _, line := range lines {
			pairs := make([]string, 0, 8)
			for _, pair := range strings.Split(line, ";") {
				pair = strings.TrimSpace(pair)
				if pair == "" || strings.HasPrefix(pair, s.prefix) {
					continue
				}
				pairs = append(pairs, pair)
			}
			if len(pairs) > 0 {
				kept = append(kept, strings.Join(pairs, "; "))
			}
		}
		if len(kept) == 0 {
			req.Header.Del("Cookie")
		} else {
			req.Header["Cookie"] = kept
		}
	}
	s.next.ServeHTTP(rw, req)
}
