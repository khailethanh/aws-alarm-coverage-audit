"""Compare the inventory with existing alarms against a policy of required alarms."""

from __future__ import annotations

from dataclasses import dataclass

import yaml

from .alarms import Alarm, index_by_target
from .inventory import Resource

# Comparison operators that mean "alarm when value goes ABOVE threshold".
_UPPER = {"GreaterThanThreshold", "GreaterThanOrEqualToThreshold"}
_LOWER = {"LessThanThreshold", "LessThanOrEqualToThreshold"}


@dataclass(frozen=True)
class Requirement:
    resource_type: str
    metric_name: str
    threshold: float | None = None
    comparison: str | None = None
    only_if: dict | None = None  # e.g. {"platform": "windows"}

    def applies_to(self, resource: Resource) -> bool:
        if resource.resource_type != self.resource_type:
            return False
        for key, expected in (self.only_if or {}).items():
            if resource.attr(key).lower() != str(expected).lower():
                return False
        return True


@dataclass(frozen=True)
class Finding:
    account_id: str
    resource_type: str
    resource_id: str
    resource_name: str
    metric_name: str
    status: str  # OK | MISSING | NO_ACTIONS | THRESHOLD_MISMATCH
    detail: str = ""
    alarm_names: str = ""


def load_policy(path: str) -> list[Requirement]:
    with open(path, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh) or {}
    reqs = []
    for rtype, items in (doc.get("required_alarms") or {}).items():
        for item in items:
            reqs.append(Requirement(
                resource_type=rtype,
                metric_name=item["metric"],
                threshold=item.get("threshold"),
                comparison=item.get("comparison"),
                only_if=item.get("only_if"),
            ))
    return reqs


def _threshold_ok(req: Requirement, alarm: Alarm) -> bool:
    if req.threshold is None or alarm.threshold is None:
        return True
    if req.comparison and alarm.comparison and req.comparison != alarm.comparison:
        return False
    op = alarm.comparison or req.comparison
    if op in _UPPER:
        return alarm.threshold <= req.threshold  # stricter or equal is fine
    if op in _LOWER:
        return alarm.threshold >= req.threshold
    return alarm.threshold == req.threshold


def evaluate(resources: list[Resource], alarms: list[Alarm],
             policy: list[Requirement]) -> list[Finding]:
    index = index_by_target(alarms)
    findings: list[Finding] = []

    for res in resources:
        if res.state.lower() in {"stopped", "terminated", "deleting"}:
            continue
        for req in policy:
            if not req.applies_to(res):
                continue
            matched = index.get((res.resource_type, res.resource_id, req.metric_name), [])
            base = dict(account_id=res.account_id, resource_type=res.resource_type,
                        resource_id=res.resource_id, resource_name=res.name,
                        metric_name=req.metric_name)
            if not matched:
                findings.append(Finding(**base, status="MISSING"))
                continue

            names = ", ".join(a.name for a in matched)
            if not any(a.actions_enabled and a.has_actions for a in matched):
                findings.append(Finding(**base, status="NO_ACTIONS", alarm_names=names,
                                        detail="alarm exists but notifies nobody"))
            elif not any(_threshold_ok(req, a) for a in matched):
                got = ", ".join(f"{a.comparison} {a.threshold}" for a in matched)
                findings.append(Finding(**base, status="THRESHOLD_MISMATCH", alarm_names=names,
                                        detail=f"expected {req.comparison} {req.threshold}, got {got}"))
            else:
                findings.append(Finding(**base, status="OK", alarm_names=names))
    return findings
