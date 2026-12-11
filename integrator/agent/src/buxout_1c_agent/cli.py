"""Command line: ``buxout-1c-agent probe|sync-once|run|status --config agent.json``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from buxout_1c_agent.agent import probe, run_forever, run_once
from buxout_1c_agent.config import load_config
from buxout_1c_agent.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="buxout-1c-agent")
    parser.add_argument("command", choices=["probe", "sync-once", "run", "status"])
    parser.add_argument("--config", required=True)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    cfg = load_config(args.config)

    if args.command == "probe":
        out = [asyncio.run(probe(ib)) for ib in cfg.infobases]
    elif args.command == "sync-once":
        store = Store(cfg.state_path)
        out = asyncio.run(run_once(cfg, store, None))
    elif args.command == "status":
        store = Store(cfg.state_path)
        out = {"outbox_pending": store.pending_count(), "runs": store.last_runs()}
    else:
        asyncio.run(run_forever(cfg))
        return 0
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2, default=str)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
