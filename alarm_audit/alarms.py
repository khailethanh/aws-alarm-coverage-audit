"""Collect CloudWatch alarms and normalise them into (resource, metric) keys.

Alarms come in two shapes:

* Classic alarms: ``MetricName``/``Namespace``/``Dimensions`` at the top level.
* Metric-math or cross-account alarms: everything lives under
  ``Metrics[].MetricStat.Metric`` and the top-level ``Dimensions`` is empty.

A naive audit that only reads the top-level fields reports every cross-account
alarm as "missing". This module handles both shapes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Iterator

# Dimension name -> resource type used for joining with the inventory.
RESOURCE_DIMENSIONS = {
    "InstanceId": "ec2",
    "DBInstanceIdentifier": "rds",
    "LoadBalancer": "alb",
    "TargetGroup": "target_group",
    "ClusterName": "eks",
}


@dataclass(frozen=True)
class AlarmTarget:
    """One (resource, metric) pair watched by an alarm."""

    resource_type: str
    resource_id: str
    namespace: str
    metric_name: str


@dataclass
class Alarm:
    name: str
    state: str
    threshold: float | None
    comparison: str | None
    actions_enabled: bool
    has_actions: bool
    account_id: str | None
    targets: list[AlarmTarget] = field(default_factory=list)


def _targets_from_metric(metric: dict) -> Iterator[AlarmTarget]:
    namespace = metric.get("Namespace", "")
    metric_name = metric.get("MetricName", "")
    for dim in metric.get("Dimensions", []) or []:
        rtype = RESOURCE_DIMENSIONS.get(dim.get("Name"))
        if rtype:
            yield AlarmTarget(rtype, dim.get("Value", ""), namespace, metric_name)


def parse_alarm(raw: dict) -> Alarm:
    """Turn a ``describe_alarms`` MetricAlarm into an :class:`Alarm`."""
    targets: list[AlarmTarget] = []
    account_id = None

    if raw.get("MetricName"):
        targets.extend(
            _targets_from_metric(
                {
                    "Namespace": raw.get("Namespace", ""),
                    "MetricName": raw["MetricName"],
                    "Dimensions": raw.get("Dimensions", []),
                }
            )
        )

    for query in raw.get("Metrics", []) or []:
        stat = query.get("MetricStat")
        if not stat:
            continue  # pure expression, no dimensions of its own
        targets.extend(_targets_from_metric(stat.get("Metric", {})))
        account_id = account_id or query.get("AccountId")

    return Alarm(
        name=raw.get("AlarmName", ""),
        state=raw.get("StateValue", "UNKNOWN"),
        threshold=raw.get("Threshold"),
        comparison=raw.get("ComparisonOperator"),
        actions_enabled=bool(raw.get("ActionsEnabled", False)),
        has_actions=bool(raw.get("AlarmActions")),
        account_id=account_id,
        targets=list(dict.fromkeys(targets)),  # de-duplicate, keep order
    )


def collect_alarms(cloudwatch_client) -> list[Alarm]:
    """Fetch every metric alarm visible to ``cloudwatch_client``."""
    paginator = cloudwatch_client.get_paginator("describe_alarms")
    alarms: list[Alarm] = []
    for page in paginator.paginate(AlarmTypes=["MetricAlarm"]):
        alarms.extend(parse_alarm(a) for a in page.get("MetricAlarms", []))
    return alarms


def index_by_target(alarms: Iterable[Alarm]) -> dict[tuple[str, str, str], list[Alarm]]:
    """Map ``(resource_type, resource_id, metric_name)`` to the alarms watching it."""
    index: dict[tuple[str, str, str], list[Alarm]] = {}
    for alarm in alarms:
        for t in alarm.targets:
            index.setdefault((t.resource_type, t.resource_id, t.metric_name), []).append(alarm)
    return index
