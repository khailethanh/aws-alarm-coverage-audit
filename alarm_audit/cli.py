"""Command-line entry point.

Example::

    alarm-audit \\
        --inventory-profile audit --aggregator aws-controltower-ConfigAggregatorForOrganization \\
        --alarms-profile monitoring --account-name-filter prod \\
        --policy policy.example.yaml --out alarm-coverage.xlsx
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter

import boto3

from .alarms import collect_alarms
from .coverage import evaluate, load_policy
from .inventory import accounts_matching, collect_inventory
from .report import write_report

log = logging.getLogger("alarm_audit")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Find AWS resources with missing or misconfigured CloudWatch alarms.")
    p.add_argument("--inventory-profile", required=True, help="profile with access to the Config aggregator")
    p.add_argument("--aggregator", required=True, help="Config aggregator name")
    p.add_argument("--alarms-profile", action="append", required=True,
                   help="profile whose alarms to read; repeat for several accounts "
                        "(use your central monitoring account if alarms are centralised)")
    p.add_argument("--account-name-filter", help="only audit accounts whose name contains this text")
    p.add_argument("--region", default="ap-southeast-1")
    p.add_argument("--policy", required=True, help="YAML file describing required alarms")
    p.add_argument("--out", default="alarm-coverage.xlsx")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")

    inv_session = boto3.Session(profile_name=args.inventory_profile, region_name=args.region)
    accounts = None
    if args.account_name_filter:
        accounts = accounts_matching(inv_session.client("organizations"), args.account_name_filter)
        log.info("%d accounts match '%s'", len(accounts), args.account_name_filter)

    resources = collect_inventory(inv_session.client("config"), args.aggregator, accounts)
    log.info("inventory: %d resources", len(resources))

    alarms = []
    for profile in args.alarms_profile:
        cw = boto3.Session(profile_name=profile, region_name=args.region).client("cloudwatch")
        got = collect_alarms(cw)
        log.info("alarms from %s: %d", profile, len(got))
        alarms.extend(got)

    findings = evaluate(resources, alarms, load_policy(args.policy))
    write_report(findings, args.out)

    counts = Counter(f.status for f in findings)
    log.info("result: %s -> %s", dict(counts), args.out)
    return 1 if counts.get("MISSING") or counts.get("NO_ACTIONS") else 0


if __name__ == "__main__":
    sys.exit(main())
