# aws-alarm-coverage-audit

Find AWS resources that have **no CloudWatch alarm**, an alarm that **notifies nobody**, or an alarm whose **threshold is looser than your policy**, across every account in an AWS Organization. The result is an Excel report you can hand to an auditor or a team lead.

It grew out of an alarm audit I ran across a large multi-account AWS Organization, where the question was simple ("does every production resource have the alarms it should?") and answering it by clicking through the console was not realistic.

## How it works

```mermaid
flowchart LR
    A[AWS Config<br/>org aggregator] -->|1 SQL query| B(Inventory<br/>EC2 · RDS · ALB · EKS)
    C[CloudWatch<br/>monitoring account] -->|describe_alarms| D(Alarms<br/>classic + metric math)
    E[policy.yaml] --> F{Join on<br/>resource + metric}
    B --> F
    D --> F
    F --> G[Excel report<br/>Missing · NoActions · ThresholdMismatch · OK]
```

Three design choices make it fast and accurate:

1. **One query instead of an assume-role loop.** The Control Tower Config aggregator already records resources from every member account. A single `select_aggregate_resource_config` call replaces logging into each account.
2. **It understands cross-account alarms.** Alarms created in a central monitoring account store their dimensions under `Metrics[].MetricStat.Metric.Dimensions`, and the top-level `Dimensions` field is empty. A naive audit reports all of them as missing. `alarms.parse_alarm` reads both shapes.
3. **The policy is data, not code.** Required alarms live in YAML, with optional thresholds and conditions such as `only_if: {platform: windows}`. Windows and Linux report memory and disk under different CloudWatch Agent metric names.

## Usage

```bash
pip install .

alarm-audit \
  --inventory-profile audit \
  --aggregator aws-controltower-ConfigAggregatorForOrganization \
  --alarms-profile monitoring \
  --account-name-filter prod \
  --policy policy.example.yaml \
  --out alarm-coverage.xlsx
```

* `--alarms-profile` can be repeated if alarms live in each workload account instead of a central one.
* The exit code is `1` when anything is `MISSING` or `NO_ACTIONS`, so the tool can run on a schedule in CI and fail loudly.

### Permissions

| Profile | Needs |
|---|---|
| inventory | `config:SelectAggregateResourceConfig`, `organizations:ListAccounts` (only with `--account-name-filter`) |
| alarms | `cloudwatch:DescribeAlarms` |

Read-only. Nothing is created or changed.

## Report

| Sheet | Meaning |
|---|---|
| Summary | Count per resource type and status |
| Missing | Resource has no alarm on a required metric |
| NoActions | Alarm exists but has actions disabled or no SNS target |
| ThresholdMismatch | Alarm is looser than the policy, e.g. CPU > 95 when the policy says > 80 |
| Ok | Covered |

Stopped and terminated resources are skipped.

## Development

```bash
pip install -e '.[dev]'
pytest
```

Tests use small fake clients rather than live AWS, so they run offline in under a second.

## Limitations

* NLB, GWLB and target-group-level alarms are not modelled yet.
* Composite alarms are ignored, because they contain no dimensions of their own.
