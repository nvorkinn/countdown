package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
)

func TestRedisOptions(t *testing.T) {
	tests := []struct {
		name         string
		env          map[string]string
		wantAddr     string
		wantDB       int
		wantPassword string
	}{
		{name: "defaults", env: map[string]string{}, wantAddr: "127.0.0.1:6379"},
		{
			name:     "REDIS_PASSWORD alone, as compose sets it",
			env:      map[string]string{"REDIS_PASSWORD": "from-env"},
			wantAddr: "127.0.0.1:6379", wantPassword: "from-env",
		},
		{
			name:     "url",
			env:      map[string]string{"REDIS_URL": "redis://redis.internal:6380/2"},
			wantAddr: "redis.internal:6380", wantDB: 2,
		},
		{
			name:     "password from the url",
			env:      map[string]string{"REDIS_URL": "redis://:from-url@127.0.0.1:6379/0"},
			wantAddr: "127.0.0.1:6379", wantPassword: "from-url",
		},
		{
			name: "REDIS_PASSWORD wins over the url's",
			env: map[string]string{
				"REDIS_URL":      "redis://:from-url@127.0.0.1:6379/0",
				"REDIS_PASSWORD": "from-env",
			},
			wantAddr: "127.0.0.1:6379", wantPassword: "from-env",
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			getenv := func(key string) string { return tt.env[key] }

			opts, err := redisOptions(getenv)
			if err != nil {
				t.Fatalf("redisOptions: %v", err)
			}
			if opts.Addr != tt.wantAddr || opts.DB != tt.wantDB || opts.Password != tt.wantPassword {
				t.Errorf("got addr %q, db %d, password %q; want %q, %d, %q",
					opts.Addr, opts.DB, opts.Password, tt.wantAddr, tt.wantDB, tt.wantPassword)
			}
		})
	}
}

func TestRedisOptionsRejectsABadURL(t *testing.T) {
	for _, url := range []string{
		"http://:hunter2@127.0.0.1:6379",
		"https://:hunter2@127.0.0.1:6379",
		"127.0.0.1:6379",
		"redis://:hunter2@127.0.0.1:port/0",
		"redis://:hunter2@127.0.0.1:6379/zero",
	} {
		t.Run(url, func(t *testing.T) {
			getenv := func(key string) string {
				if key == "REDIS_URL" {
					return url
				}
				return ""
			}

			_, err := redisOptions(getenv)

			if err == nil {
				t.Fatal("want an error")
			}
			if strings.Contains(err.Error(), "hunter2") {
				t.Errorf("the error gives away the password, and errors get logged: %v", err)
			}
		})
	}
}

func TestLoggerWritesTheFieldsVictoriaLogsReads(t *testing.T) {
	var out bytes.Buffer
	logger := newLogger(&out)

	logger.Info("Read the subscriptions", "positions", 2)
	logger.Warn("A feed failed")

	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 2 {
		t.Fatalf("want 2 lines, got %d: %q", len(lines), out.String())
	}
	var info, warn map[string]any
	if err := json.Unmarshal([]byte(lines[0]), &info); err != nil {
		t.Fatalf("not JSON: %q", lines[0])
	}
	if err := json.Unmarshal([]byte(lines[1]), &warn); err != nil {
		t.Fatalf("not JSON: %q", lines[1])
	}

	if info["_msg"] != "Read the subscriptions" || info["level"] != "info" || info["positions"] != 2.0 {
		t.Errorf("info line: %v", info)
	}
	if warn["level"] != "warn" {
		t.Errorf("want level warn, got %v", warn["level"])
	}
	for _, field := range []string{"time", "msg"} {
		if _, ok := info[field]; ok {
			t.Errorf("want no %q field: the log driver stamps the time, and VictoriaLogs reads _msg", field)
		}
	}
}
