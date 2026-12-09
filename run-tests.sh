#!/usr/bin/env bash
# Unit + API + engine-integration tests (deterministic, MockFish-driven).
# The real-Stockfish test auto-runs when a binary is available.
cd "$(dirname "$0")"
exec .venv/bin/python -m pytest tests/ -q "$@"
