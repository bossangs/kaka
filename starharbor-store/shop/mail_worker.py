"""Run the buyer delivery mail queue: python -m shop.mail_worker."""
import argparse
import signal
import time
from . import create_app
from .mailer import process_batch, mail_status


def main(argv=None):
    parser = argparse.ArgumentParser(description="STARHARBOR delivery mail worker")
    parser.add_argument("--once", action="store_true", help="process one batch and exit")
    parser.add_argument("--interval", type=float, default=5.0, help="poll interval in seconds")
    args = parser.parse_args(argv)
    app = create_app()
    stopping = {"value": False}
    def stop(_signum, _frame):
        stopping["value"] = True
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    if args.once:
        process_batch(app)
        return 0
    while not stopping["value"]:
        if mail_status()["enabled"]:
            process_batch(app)
        stopping["value"] = stopping["value"] or False
        if not stopping["value"]:
            time.sleep(max(0.1, args.interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
