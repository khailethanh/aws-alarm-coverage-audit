"""Build a resource inventory across an AWS Organization with one API.

AWS Config's organization aggregator already records resources from every
member account, so a single ``select_aggregate_resource_config`` query replaces
an assume-role loop over dozens of accounts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

QUERY = """
SELECT accountId, awsRegion, resourceType, resourceId, resourceName, arn, tags, configuration
WHERE resourceType IN (
  'AWS::EC2::Instance',
  'AWS::RDS::DBInstance',
  'AWS::ElasticLoadBalancingV2::LoadBalancer',
  'AWS::EKS::Cluster'
)
"""

CONFIG_TYPE_TO_RESOURCE = {
    "AWS::EC2::Instance": "ec2",
    "AWS::RDS::DBInstance": "rds",
    "AWS::ElasticLoadBalancingV2::LoadBalancer": "alb",
    "AWS::EKS::Cluster": "eks",
}


@dataclass(frozen=True)
class Resource:
    account_id: str
    region: str
    resource_type: str
    resource_id: str  # value as it appears in CloudWatch dimensions
    name: str
    state: str
    attributes: tuple[tuple[str, str], ...] = ()

    def attr(self, key: str, default: str = "") -> str:
        return dict(self.attributes).get(key, default)


def alb_dimension_from_arn(arn: str) -> str:
    """``arn:...:loadbalancer/app/my-alb/abc123`` -> ``app/my-alb/abc123``."""
    marker = ":loadbalancer/"
    return arn.split(marker, 1)[1] if marker in arn else arn


def _name_tag(tags: list[dict] | None) -> str:
    for tag in tags or []:
        if tag.get("key") == "Name" or tag.get("Key") == "Name":
            return tag.get("value", tag.get("Value", ""))
    return ""


def parse_config_item(item: dict) -> Resource | None:
    rtype = CONFIG_TYPE_TO_RESOURCE.get(item.get("resourceType", ""))
    if not rtype:
        return None
    config = item.get("configuration") or {}
    if isinstance(config, str):
        config = json.loads(config)

    if rtype == "ec2":
        rid = item["resourceId"]
        state = (config.get("state") or {}).get("name", "")
        attrs = (("platform", config.get("platform") or "linux"),
                 ("instance_type", config.get("instanceType", "")))
    elif rtype == "rds":
        rid = item.get("resourceName") or config.get("dBInstanceIdentifier", "")
        state = config.get("dBInstanceStatus", "")
        attrs = (("engine", config.get("engine", "")),
                 ("instance_class", config.get("dBInstanceClass", "")),
                 ("allocated_storage_gb", str(config.get("allocatedStorage", ""))))
    elif rtype == "alb":
        if config.get("type", "application") != "application":
            return None  # NLB/GWLB use different metrics; out of scope
        rid = alb_dimension_from_arn(item.get("arn", ""))
        state = (config.get("state") or {}).get("code", "")
        attrs = (("scheme", config.get("scheme", "")),)
    else:  # eks
        rid = item.get("resourceName") or item["resourceId"]
        state = config.get("status", "")
        attrs = (("version", config.get("version", "")),)

    return Resource(
        account_id=item.get("accountId", ""),
        region=item.get("awsRegion", ""),
        resource_type=rtype,
        resource_id=rid,
        name=_name_tag(item.get("tags")) or item.get("resourceName", "") or rid,
        state=state,
        attributes=attrs,
    )


def collect_inventory(config_client, aggregator_name: str,
                      account_ids: set[str] | None = None) -> list[Resource]:
    """Query the aggregator and return parsed resources.

    ``account_ids`` optionally limits the result, e.g. to production accounts.
    """
    resources: list[Resource] = []
    token = None
    while True:
        kwargs = {"Expression": QUERY, "ConfigurationAggregatorName": aggregator_name, "Limit": 100}
        if token:
            kwargs["NextToken"] = token
        resp = config_client.select_aggregate_resource_config(**kwargs)
        for raw in resp.get("Results", []):
            res = parse_config_item(json.loads(raw))
            if res and (not account_ids or res.account_id in account_ids):
                resources.append(res)
        token = resp.get("NextToken")
        if not token:
            return resources


def accounts_matching(org_client, name_contains: str) -> set[str]:
    """Return IDs of active accounts whose name contains ``name_contains``."""
    ids: set[str] = set()
    for page in org_client.get_paginator("list_accounts").paginate():
        for acct in page["Accounts"]:
            if acct["Status"] == "ACTIVE" and name_contains.lower() in acct["Name"].lower():
                ids.add(acct["Id"])
    return ids
