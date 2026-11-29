"""~/.ssh/config parser — faithful Python port of GTopCore/SSHConfigParser.swift.

Supports: Include (recursive, glob + brace expansion, cycle-safe, file-count
capped), multi-alias Host lines, first-value-wins semantics, Key=Value,
quoted values, inline comments, `# @group:` comment groups, and skipping of
Match blocks / wildcard / negated aliases.
"""
from __future__ import annotations

import glob as globlib
import os
import re
from pathlib import Path

from .models import SSHHostConfig


class SSHConfigParseError(Exception):
    def __init__(self, kind: str, path: str, reason: str = ""):
        self.kind = kind
        self.path = path
        self.reason = reason
        if kind == "fileNotFound":
            super().__init__(f"找不到 SSH 配置文件：{path}")
        else:
            super().__init__(f"无法读取 SSH 配置文件 {path}：{reason}")


_KEY_RE = re.compile(r"^[A-Za-z0-9_]+$")


def expand_tilde(path: str) -> str:
    if path == "~":
        return str(Path.home())
    if path.startswith("~/"):
        return str(Path(os.path.expanduser("~")) / path[2:])
    return path


def _expand_braces(pattern: str) -> list[str]:
    """Expand {a,b} alternations like glob(3) GLOB_BRACE (OpenSSH Include)."""
    i = pattern.find("{")
    if i == -1:
        return [pattern]
    depth = 0
    start = 0
    segments: list[str] = []
    for idx, ch in enumerate(pattern):
        if ch == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                segments = _split_top_level_commas(pattern[start + 1:idx])
                prefix = pattern[:start]
                suffix = pattern[idx + 1:]
                results: list[str] = []
                for seg in segments:
                    results.extend(_expand_braces(prefix + seg + suffix))
                return results
    return [pattern]


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current = ""
    for ch in text:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        if depth != 0:
            current += ch
            continue
        if ch == ",":
            parts.append(current)
            current = ""
        else:
            current += ch
    parts.append(current)
    return parts or [""]


def _is_concrete_host_alias(token: str) -> bool:
    if not token:
        return False
    if token.startswith("!"):
        return False
    if "*" in token or "?" in token:
        return False
    return True


def _extract_comment_group(comment_line: str) -> str | None:
    """Supports `# @group: A100 集群`, `# group: Lab`, `# @tag: Prod`."""
    body = comment_line.lstrip("#").lstrip(" \t")
    lower = body.lower()
    for prefix in ("@group:", "@group ", "group:", "@tag:", "tag:"):
        if lower.startswith(prefix):
            value = body[len(prefix):].strip()
            return value if value else None
    return None


def _strip_inline_comment(line: str) -> str:
    result = ""
    in_double_quote = False
    in_single_quote = False
    for ch in line:
        if ch == '"' and not in_single_quote:
            in_double_quote = not in_double_quote
            result += ch
        elif ch == "'" and not in_double_quote:
            in_single_quote = not in_single_quote
            result += ch
        elif ch == "#" and not in_double_quote and not in_single_quote:
            break
        else:
            result += ch
    return result.strip()


def _split_directive(line: str) -> tuple[str, str] | None:
    """OpenSSH accepts whitespace or '=' between keyword and arguments."""
    idx = 0
    while idx < len(line):
        ch = line[idx]
        if ch in (" ", "\t", "="):
            break
        idx += 1
    key = line[:idx].strip()
    if not key or idx >= len(line):
        return None
    rest = line[idx:].strip()
    if rest.startswith("="):
        rest = rest[1:].strip()
    if not rest:
        return None
    return key, rest


def _tokenize_arguments(raw: str) -> list[str]:
    tokens: list[str] = []
    current = ""
    in_double_quote = False
    in_single_quote = False
    for ch in raw:
        if ch == '"' and not in_single_quote:
            in_double_quote = not in_double_quote
        elif ch == "'" and not in_double_quote:
            in_single_quote = not in_single_quote
        elif ch in (" ", "\t") and not in_double_quote and not in_single_quote:
            if current:
                tokens.append(current)
                current = ""
        else:
            current += ch
    if current:
        tokens.append(current)
    return tokens


def _unquote(value: str) -> str:
    trimmed = value.strip()
    if len(trimmed) >= 2 and (
        (trimmed.startswith('"') and trimmed.endswith('"'))
        or (trimmed.startswith("'") and trimmed.endswith("'"))
    ):
        return trimmed[1:-1]
    return trimmed


def _resolve_include_pattern(pattern: str, base_dir: str) -> list[str]:
    if pattern.startswith("~") or pattern.startswith("/"):
        expanded = expand_tilde(pattern) if pattern.startswith("~") else pattern
    else:
        expanded = str(Path(base_dir) / pattern)

    results: list[str] = []
    for brace_variant in _expand_braces(expanded):
        for candidate in sorted(globlib.glob(brace_variant)):
            if os.path.isfile(candidate):
                results.append(candidate)
    return results


class SSHConfigParser:
    MAX_FILES = 200
    MAX_FILE_SIZE = 2 * 1024 * 1024

    def parse_file(self, path: str) -> list[SSHHostConfig]:
        expanded_path = expand_tilde(path)
        if not os.path.isfile(expanded_path):
            raise SSHConfigParseError("fileNotFound", path)
        visited: set[str] = set()
        host_order: list[str] = []
        host_map: dict[str, SSHHostConfig] = {}
        base_dir = str(Path(expanded_path).parent)
        self._parse_recursive(expanded_path, base_dir, visited, host_order, host_map)
        return [host_map[a] for a in host_order]

    def parse_content(
        self,
        content: str,
        source_file: str = "~/.ssh/config",
        include_base_dir: str | None = None,
    ) -> list[SSHHostConfig]:
        visited: set[str] = set()
        host_order: list[str] = []
        host_map: dict[str, SSHHostConfig] = {}
        self._parse_lines(content, source_file, include_base_dir, visited, host_order, host_map)
        return [host_map[a] for a in host_order]

    # ------------------------------------------------------------------

    def _parse_recursive(
        self,
        file_path: str,
        base_dir: str,
        visited: set[str],
        host_order: list[str],
        host_map: dict[str, SSHHostConfig],
    ) -> None:
        # Safety cap against overly broad Include globs (e.g., `Include *`)
        if len(visited) >= self.MAX_FILES:
            return
        canonical = os.path.realpath(file_path)
        if canonical in visited:
            return
        visited.add(canonical)

        try:
            if os.path.getsize(canonical) > self.MAX_FILE_SIZE:
                return
        except OSError:
            return

        try:
            with open(canonical, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError as exc:
            raise SSHConfigParseError("unreadable", canonical, str(exc)) from exc

        self._parse_lines(content, canonical, base_dir, visited, host_order, host_map)

    def _parse_lines(
        self,
        content: str,
        source_file: str,
        base_dir: str | None,
        visited: set[str],
        host_order: list[str],
        host_map: dict[str, SSHHostConfig],
    ) -> None:
        active_aliases: list[str] = []
        pending_comment_group: str | None = None
        in_match_block = False

        for raw_line in content.splitlines():
            trimmed = raw_line.strip()
            if not trimmed:
                pending_comment_group = None
                continue

            if trimmed.startswith("#"):
                group = _extract_comment_group(trimmed)
                if group is not None:
                    pending_comment_group = group
                continue

            stripped = _strip_inline_comment(trimmed)
            if not stripped:
                continue

            directive = _split_directive(stripped)
            if directive is None:
                continue
            key, raw_value = directive
            key = key.lower()

            if key == "include":
                if base_dir is None:
                    continue
                for pattern in _tokenize_arguments(raw_value):
                    for included_path in _resolve_include_pattern(pattern, base_dir):
                        try:
                            self._parse_recursive(
                                included_path, base_dir, visited, host_order, host_map
                            )
                        except SSHConfigParseError:
                            pass
                pending_comment_group = None

            elif key == "match":
                in_match_block = True
                active_aliases = []
                pending_comment_group = None

            elif key == "host":
                in_match_block = False
                concrete: list[str] = []
                for token in _tokenize_arguments(raw_value):
                    if _is_concrete_host_alias(token):
                        concrete.append(token)
                        if token not in host_map:
                            host_order.append(token)
                            host_map[token] = SSHHostConfig(
                                alias=token,
                                source_file=source_file,
                                comment_group=pending_comment_group,
                            )
                        elif host_map[token].comment_group is None and pending_comment_group:
                            host_map[token].comment_group = pending_comment_group
                active_aliases = concrete
                pending_comment_group = None

            else:
                pending_comment_group = None
                if in_match_block or not active_aliases:
                    continue
                value = _unquote(raw_value)
                for alias in active_aliases:
                    entry = host_map.get(alias)
                    if entry is None:
                        continue
                    # OpenSSH uses first-obtained value for each parameter
                    if key == "hostname" and entry.host_name is None:
                        entry.host_name = value
                    elif key == "user" and entry.user is None:
                        entry.user = value
                    elif key == "port" and entry.port is None:
                        try:
                            entry.port = int(value)
                        except ValueError:
                            pass
                    elif key == "proxyjump" and entry.proxy_jump is None:
                        entry.proxy_jump = value
                    elif key == "identityfile" and entry.identity_file is None:
                        entry.identity_file = value
