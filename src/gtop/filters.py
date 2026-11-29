"""Filter rule engine — port of GTopCore/FilterRuleEngine.swift.

Precedence: manual per-host override > exclude rules > include rules >
auto-connect-when-no-include-rules. Comma-separated patterns are OR'd for
all non-regex modes. Glob patterns use the same manual glob→regex expansion
as the Swift core (case-insensitive, full match).
"""
from __future__ import annotations

import re
from pathlib import Path

from .models import (
    AppSettings,
    HostFilterRule,
    HostRuleEvaluation,
    ManualHostOverride,
    RuleAction,
    RuleMatchField,
    RuleMatchMode,
    SSHHostConfig,
)

_DEFAULT_GROUP = "默认分组"


def _glob_to_regex(glob: str) -> str:
    regex = "^"
    for ch in glob:
        if ch == "*":
            regex += ".*"
        elif ch == "?":
            regex += "."
        elif ch in ".+^$()[]{}|\\":
            regex += "\\" + ch
        else:
            regex += ch
    regex += "$"
    return regex


def _match_single(value: str, pattern: str, mode: RuleMatchMode) -> bool:
    if mode is RuleMatchMode.contains:
        return pattern.lower() in value.lower()
    if mode is RuleMatchMode.prefix:
        return value.lower().startswith(pattern.lower())
    if mode is RuleMatchMode.suffix:
        return value.lower().endswith(pattern.lower())
    if mode is RuleMatchMode.glob:
        try:
            return re.match(_glob_to_regex(pattern), value, re.IGNORECASE) is not None
        except re.error:
            return False
    if mode is RuleMatchMode.regex:
        try:
            return re.match(pattern, value, re.IGNORECASE) is not None
        except re.error:
            return False
    return False


def _field_values(field: RuleMatchField, host: SSHHostConfig) -> list[str]:
    if field is RuleMatchField.alias:
        return [host.alias]
    if field is RuleMatchField.host_name:
        return [host.host_name] if host.host_name else []
    if field is RuleMatchField.user:
        return [host.user] if host.user else []
    if field is RuleMatchField.proxy_jump:
        return [host.proxy_jump] if host.proxy_jump else []
    if field is RuleMatchField.source_file:
        return [host.source_file, host.source_file_name]
    # any
    values = [host.alias, host.source_file_name]
    if host.host_name:
        values.append(host.host_name)
    if host.user:
        values.append(host.user)
    if host.proxy_jump:
        values.append(host.proxy_jump)
    if host.comment_group:
        values.append(host.comment_group)
    return values


class FilterRuleEngine:
    def evaluate(self, host: SSHHostConfig, settings: AppSettings) -> HostRuleEvaluation:
        enabled_rules = [r for r in settings.rules if r.is_enabled]
        exclude_rules = [r for r in enabled_rules if r.action is RuleAction.exclude]
        include_rules = [r for r in enabled_rules if r.action is RuleAction.include]

        # Determine matching include rule first for group assignment even if overridden
        matched_include = next((r for r in include_rules if self.matches(rule=r, host=host)), None)
        matched_exclude = next((r for r in exclude_rules if self.matches(rule=r, host=host)), None)

        resolved_group = self._resolve_group(
            host,
            custom_group=settings.custom_groups.get(host.alias),
            matched_include_rule=matched_include,
        )

        # 1. Manual per-host override always takes precedence
        override_mode = settings.manual_overrides.get(host.alias, ManualHostOverride.auto)
        if override_mode is ManualHostOverride.force_enable:
            return HostRuleEvaluation(
                is_monitored=True,
                group=resolved_group,
                matched_rule_id=matched_include.id if matched_include else None,
                reason="已手动选中",
            )
        if override_mode is ManualHostOverride.force_disable:
            return HostRuleEvaluation(
                is_monitored=False,
                group=resolved_group,
                matched_rule_id=None,
                reason="已手动取消",
            )

        # 2. Exclude rules take precedence over include rules
        if matched_exclude is not None:
            return HostRuleEvaluation(
                is_monitored=False,
                group=resolved_group,
                matched_rule_id=matched_exclude.id,
                reason=f"命中排除规则：{matched_exclude.name}",
            )

        # 3. Include rules (whitelist)
        if include_rules:
            if matched_include is not None:
                return HostRuleEvaluation(
                    is_monitored=True,
                    group=resolved_group,
                    matched_rule_id=matched_include.id,
                    reason=f"命中包含规则：{matched_include.name}",
                )
            return HostRuleEvaluation(
                is_monitored=False,
                group=resolved_group,
                matched_rule_id=None,
                reason="未选中（未命中包含规则）",
            )

        # 4. No include rules enabled
        if settings.auto_connect_when_no_include_rules:
            return HostRuleEvaluation(
                is_monitored=True,
                group=resolved_group,
                matched_rule_id=None,
                reason="未配置包含规则（默认全连）",
            )
        return HostRuleEvaluation(
            is_monitored=False,
            group=resolved_group,
            matched_rule_id=None,
            reason="未选中（不发起连接）",
        )

    def matches(self, rule: HostFilterRule, host: SSHHostConfig) -> bool:
        raw_pattern = rule.pattern.strip()
        if not raw_pattern:
            return False

        # Non-regex modes: comma separates multiple OR patterns
        if rule.mode is RuleMatchMode.regex:
            sub_patterns = [raw_pattern]
        else:
            sub_patterns = [p.strip() for p in raw_pattern.split(",") if p.strip()]

        candidate_values = _field_values(rule.field, host)
        if not candidate_values:
            return False

        for sub_pattern in sub_patterns:
            for value in candidate_values:
                if _match_single(value, sub_pattern, rule.mode):
                    return True
        return False

    @staticmethod
    def is_valid_pattern(pattern: str, mode: RuleMatchMode) -> bool:
        trimmed = pattern.strip()
        if not trimmed:
            return False
        if mode is RuleMatchMode.regex:
            try:
                re.compile(trimmed, re.IGNORECASE)
                return True
            except re.error:
                return False
        return True

    def _resolve_group(
        self,
        host: SSHHostConfig,
        custom_group: str | None,
        matched_include_rule: HostFilterRule | None,
    ) -> str:
        if custom_group and custom_group.strip():
            return custom_group.strip()
        if matched_include_rule and matched_include_rule.assign_group.strip():
            return matched_include_rule.assign_group.strip()
        if host.comment_group and host.comment_group.strip():
            return host.comment_group.strip()
        file_name = host.source_file_name
        if file_name and file_name != "config":
            base = Path(file_name).stem
            if base:
                return base
        return _DEFAULT_GROUP
