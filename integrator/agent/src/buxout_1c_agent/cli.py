"""Command line.

``buxout-1c-agent probe|sync-once|run|status --config agent.json``
``buxout-1c-agent eventlog --base D:/1C_test/Khania_copy [--after 0] [--limit 50]``
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from buxout_1c_agent import eventlog
from buxout_1c_agent.agent import probe, run_forever, run_once
from buxout_1c_agent.config import load_config
from buxout_1c_agent.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="buxout-1c-agent")
    parser.add_argument("command", choices=["probe", "sync-once", "run", "status", "eventlog"])
    parser.add_argument("--config")
    parser.add_argument("--base", help="file infobase folder (eventlog command)")
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    if args.command == "eventlog":
        if not args.base:
            parser.error("eventlog needs --base")
        fmt = eventlog.detect_format(args.base)
        result: dict = {"format": fmt}
        if fmt["format"] == "sqlite":
            result["layout"] = eventlog.inspect(fmt["path"])
            try:
                result["events"] = [
                    e.__dict__
                    for e in eventlog.read_events(
                        fmt["path"], after_row_id=args.after, limit=args.limit
                    )
                ]
            except eventlog.EventLogError as exc:
                result["error"] = str(exc)
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2, default=str)
        sys.stdout.write("\n")
        return 0
    if not args.config:
        parser.error("--config is required")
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
