"""Filter rule engine tests — port of FilterRuleEngineTests.swift."""
import pytest

from gtop.filters import FilterRuleEngine
from gtop.models import (
    AppSettings,
    HostFilterRule,
    ManualHostOverride,
    RuleAction,
    RuleMatchField,
    RuleMatchMode,
    SSHHostConfig,
)


class TestDefaultNoAutoConnect:
    def test_defaults_never_auto_connect_unselected(self):
        engine = FilterRuleEngine()
        defaults = AppSettings()
        candidates = [
            SSHHostConfig(alias="gpu-h100-01", host_name="10.0.0.1"),
            SSHHostConfig(alias="lab-server", host_name="10.0.0.2"),
            SSHHostConfig(alias="github.com", host_name="github.com"),
        ]
        for host in candidates:
            evaluation = engine.evaluate(host, defaults)
            assert not evaluation.is_monitored, f"Host {host.alias} should NOT be auto-monitored"

        selected = AppSettings.from_dict(defaults.to_dict())
        selected.manual_overrides["gpu-h100-01"] = ManualHostOverride.force_enable
        assert engine.evaluate(candidates[0], selected).is_monitored
        assert not engine.evaluate(candidates[1], selected).is_monitored
        assert not engine.evaluate(candidates[2], selected).is_monitored


class TestRulePrecedence:
    def test_override_beats_exclude_beats_include(self):
        engine = FilterRuleEngine()
        gpu_host = SSHHostConfig(
            alias="gpu-a100-01", host_name="10.0.0.11", user="ml",
            source_file="~/.ssh/conf.d/prod.conf",
        )
        github_host = SSHHostConfig(
            alias="github-gpu-mirror", host_name="github.com", user="git",
            source_file="~/.ssh/config",
        )
        random_host = SSHHostConfig(
            alias="web-server-01", host_name="10.0.0.99", user="www",
            source_file="~/.ssh/config",
        )

        settings = AppSettings(
            rules=[
                HostFilterRule(
                    name="Exclude GitHub",
                    action=RuleAction.exclude,
                    field=RuleMatchField.any,
                    mode=RuleMatchMode.glob,
                    pattern="*github.com",
                ),
                HostFilterRule(
                    name="Include GPUs",
                    action=RuleAction.include,
                    field=RuleMatchField.alias,
                    mode=RuleMatchMode.glob,
                    pattern="*gpu*,*a100*",
                    assign_group="A100 集群",
                ),
            ],
            auto_connect_when_no_include_rules=False,
        )

        eval_gpu = engine.evaluate(gpu_host, settings)
        assert eval_gpu.is_monitored
        assert eval_gpu.group == "A100 集群"

        # Matches BOTH include and exclude -> exclude wins
        eval_gh = engine.evaluate(github_host, settings)
        assert not eval_gh.is_monitored

        # Matches nothing -> excluded by whitelist
        eval_web = engine.evaluate(random_host, settings)
        assert not eval_web.is_monitored

        # Force enable overrides exclude
        settings.manual_overrides[random_host.alias] = ManualHostOverride.force_enable
        settings.custom_groups[random_host.alias] = "手动分组"
        eval_forced = engine.evaluate(random_host, settings)
        assert eval_forced.is_monitored
        assert eval_forced.group == "手动分组"

        # Force disable overrides include
        settings.manual_overrides[gpu_host.alias] = ManualHostOverride.force_disable
        eval_disabled = engine.evaluate(gpu_host, settings)
        assert not eval_disabled.is_monitored


class TestRegexMatching:
    def test_valid_and_invalid_regex(self):
        engine = FilterRuleEngine()
        host = SSHHostConfig(alias="train-node-08", host_name="10.12.0.8")
        valid_rule = HostFilterRule(
            name="Regex",
            action=RuleAction.include,
            mode=RuleMatchMode.regex,
            pattern=r"^train-node-\d{2}$",
        )
        assert FilterRuleEngine.is_valid_pattern(valid_rule.pattern, RuleMatchMode.regex)
        assert engine.matches(valid_rule, host)

        invalid_rule = HostFilterRule(
            name="Bad Regex",
            action=RuleAction.include,
            mode=RuleMatchMode.regex,
            pattern="[unclosed",
        )
        assert not FilterRuleEngine.is_valid_pattern(invalid_rule.pattern, RuleMatchMode.regex)
        assert not engine.matches(invalid_rule, host)  # fails safely


class TestGroupFallbacks:
    def test_source_file_name_as_group(self):
        engine = FilterRuleEngine()
        host = SSHHostConfig(alias="node-1", source_file="/Users/me/.ssh/conf.d/stanford-lab.conf")
        settings = AppSettings(rules=[], auto_connect_when_no_include_rules=True)
        evaluation = engine.evaluate(host, settings)
        assert evaluation.is_monitored
        assert evaluation.group == "stanford-lab"


class TestSettingsRoundTrip:
    def test_json_round_trip_preserves_semantics(self):
        settings = AppSettings()
        settings.manual_overrides["gpu-a"] = ManualHostOverride.force_enable
        settings.custom_groups["gpu-a"] = "生产集群"
        restored = AppSettings.from_dict(settings.to_dict())
        assert restored.manual_overrides == settings.manual_overrides
        assert restored.custom_groups == settings.custom_groups
        assert restored.rules[0].pattern == settings.rules[0].pattern
        assert restored.idle_threshold.max_gpu_utilization == settings.idle_threshold.max_gpu_utilization
        assert not restored.auto_connect_when_no_include_rules
