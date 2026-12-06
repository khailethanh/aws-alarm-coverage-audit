import json

from openpyxl import load_workbook

from alarm_audit.alarms import collect_alarms, parse_alarm
from alarm_audit.coverage import Requirement, evaluate, load_policy
from alarm_audit.inventory import collect_inventory, parse_config_item
from alarm_audit.report import write_report

ACCOUNT = "111111111111"


def classic_alarm(name, instance_id, metric="CPUUtilization", threshold=80.0,
                  op="GreaterThanThreshold", actions=True):
    return {
        "AlarmName": name, "StateValue": "OK", "MetricName": metric,
        "Namespace": "AWS/EC2", "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
        "Threshold": threshold, "ComparisonOperator": op, "ActionsEnabled": True,
        "AlarmActions": ["arn:aws:sns:ap-southeast-1:111111111111:alerts"] if actions else [],
    }


def cross_account_alarm(name, db_id):
    # Shape returned for alarms created in a monitoring account over another account's metric.
    return {
        "AlarmName": name, "StateValue": "OK", "Dimensions": [],
        "Metrics": [{
            "Id": "m1", "AccountId": ACCOUNT, "ReturnData": True,
            "MetricStat": {"Metric": {"Namespace": "AWS/RDS", "MetricName": "CPUUtilization",
                                       "Dimensions": [{"Name": "DBInstanceIdentifier", "Value": db_id}]},
                           "Period": 300, "Stat": "Average"},
        }],
        "Threshold": 80.0, "ComparisonOperator": "GreaterThanThreshold",
        "ActionsEnabled": True, "AlarmActions": ["arn:aws:sns:x"],
    }


def ec2_item(instance_id, platform=None, state="running"):
    return {"accountId": ACCOUNT, "awsRegion": "ap-southeast-1", "resourceType": "AWS::EC2::Instance",
            "resourceId": instance_id, "tags": [{"key": "Name", "value": "web-1"}],
            "configuration": {"state": {"name": state}, "platform": platform, "instanceType": "t3.small"}}


def test_parse_classic_alarm():
    a = parse_alarm(classic_alarm("cpu", "i-abc"))
    assert [(t.resource_type, t.resource_id, t.metric_name) for t in a.targets] == [("ec2", "i-abc", "CPUUtilization")]
    assert a.has_actions and a.actions_enabled


def test_parse_cross_account_alarm_reads_metric_stat():
    a = parse_alarm(cross_account_alarm("db-cpu", "orders-db"))
    assert a.account_id == ACCOUNT
    assert a.targets[0].resource_type == "rds"
    assert a.targets[0].resource_id == "orders-db"


def test_parse_config_items():
    ec2 = parse_config_item(ec2_item("i-abc", platform="windows"))
    assert ec2.resource_id == "i-abc" and ec2.attr("platform") == "windows" and ec2.name == "web-1"

    alb = parse_config_item({
        "accountId": ACCOUNT, "awsRegion": "ap-southeast-1",
        "resourceType": "AWS::ElasticLoadBalancingV2::LoadBalancer", "resourceId": "x",
        "arn": "arn:aws:elasticloadbalancing:ap-southeast-1:111111111111:loadbalancer/app/web/abc123",
        "configuration": json.dumps({"type": "application", "state": {"code": "active"}}),
    })
    assert alb.resource_id == "app/web/abc123"

    nlb = parse_config_item({"resourceType": "AWS::ElasticLoadBalancingV2::LoadBalancer",
                             "arn": "arn:...:loadbalancer/net/x/1", "configuration": {"type": "network"}})
    assert nlb is None


def test_evaluate_statuses():
    resources = [parse_config_item(ec2_item(i)) for i in ("i-ok", "i-missing", "i-loose", "i-silent")]
    resources.append(parse_config_item(ec2_item("i-stopped", state="stopped")))
    alarms = [parse_alarm(classic_alarm("a", "i-ok", threshold=75)),
              parse_alarm(classic_alarm("b", "i-loose", threshold=95)),
              parse_alarm(classic_alarm("c", "i-silent", actions=False))]
    policy = [Requirement("ec2", "CPUUtilization", threshold=80, comparison="GreaterThanThreshold")]

    status = {f.resource_id: f.status for f in evaluate(resources, alarms, policy)}
    assert status == {"i-ok": "OK", "i-missing": "MISSING",
                      "i-loose": "THRESHOLD_MISMATCH", "i-silent": "NO_ACTIONS"}


def test_only_if_filters_by_platform():
    win = parse_config_item(ec2_item("i-win", platform="windows"))
    lin = parse_config_item(ec2_item("i-lin"))
    policy = [Requirement("ec2", "mem_used_percent", only_if={"platform": "linux"})]
    assert [f.resource_id for f in evaluate([win, lin], [], policy)] == ["i-lin"]


class FakePaginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **_):
        return iter(self.pages)


class FakeCloudWatch:
    def get_paginator(self, name):
        assert name == "describe_alarms"
        return FakePaginator([{"MetricAlarms": [classic_alarm("a", "i-1")]},
                              {"MetricAlarms": [cross_account_alarm("b", "db-1")]}])


class FakeConfig:
    def __init__(self):
        self.calls = 0

    def select_aggregate_resource_config(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return {"Results": [json.dumps(ec2_item("i-1"))], "NextToken": "t"}
        assert kwargs["NextToken"] == "t"
        return {"Results": [json.dumps(dict(ec2_item("i-2"), accountId="222222222222"))]}


def test_collectors_paginate_and_filter():
    assert len(collect_alarms(FakeCloudWatch())) == 2
    res = collect_inventory(FakeConfig(), "agg", account_ids={ACCOUNT})
    assert [r.resource_id for r in res] == ["i-1"]


def test_policy_and_report(tmp_path):
    policy = load_policy("policy.example.yaml")
    assert any(r.only_if == {"platform": "windows"} for r in policy)

    findings = evaluate([parse_config_item(ec2_item("i-1"))], [], policy)
    out = tmp_path / "report.xlsx"
    write_report(findings, str(out))
    wb = load_workbook(out)
    assert wb.sheetnames[0] == "Summary"
    assert "Missing" in wb.sheetnames
