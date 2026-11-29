"""SSH config parser tests — port of SSHConfigParserTests.swift."""
from gtop.ssh_config import SSHConfigParser, SSHConfigParseError

SAMPLE_CONFIG = """# Global defaults
Host *
    ServerAliveInterval 60
    User fallback

# @group: H100 集群
Host gpu-h100-01 gpu-h100-02 !gpu-bad *wildcard*
    HostName 10.20.30.40
    User=mlops
    Port 2222 # custom ssh port
    ProxyJump bastion-prod
    IdentityFile "~/.ssh/id ed25519"

Host gpu-h100-01
    # Duplicate block should NOT overwrite first-seen HostName per OpenSSH semantics
    HostName 10.99.99.99
    User seconduser
"""


class TestBasicParsing:
    def test_multi_alias_first_value_wins_and_comment_groups(self):
        parser = SSHConfigParser()
        hosts = parser.parse_content(SAMPLE_CONFIG, source_file="/Users/test/.ssh/config")
        assert [h.alias for h in hosts] == ["gpu-h100-01", "gpu-h100-02"]

        first = hosts[0]
        assert first.host_name == "10.20.30.40"
        assert first.user == "mlops"
        assert first.port == 2222
        assert first.proxy_jump == "bastion-prod"
        # Note: quotes are stripped, so the inner space IS part of the value
        assert first.identity_file == "~/.ssh/id ed25519"
        assert first.comment_group == "H100 集群"

    def test_wildcards_and_negations_skipped(self):
        parser = SSHConfigParser()
        hosts = parser.parse_content(SAMPLE_CONFIG)
        aliases = {h.alias for h in hosts}
        assert "gpu-bad" not in aliases
        assert not any("*" in a for a in aliases)


class TestIncludeRecursion:
    def test_recursive_include_globs_with_cycle_safety(self, tmp_path):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        main_config = tmp_path / "config"
        lab_config = conf_d / "lab.conf"
        prod_config = conf_d / "prod.conf"

        main_config.write_text(
            "Include conf.d/*.conf\n\n"
            "Host github.com\n"
            "    HostName github.com\n"
            "    User git\n",
            encoding="utf-8",
        )
        # Include back to main config to verify cycle detection doesn't hang
        lab_config.write_text(
            "Include ../config\n\n"
            "Host lab-4090\n"
            "    HostName 192.168.1.10\n"
            "    User researcher\n",
            encoding="utf-8",
        )
        prod_config.write_text(
            "Host prod-a100\n"
            "    HostName 10.0.1.5\n"
            "    User ops\n",
            encoding="utf-8",
        )

        parser = SSHConfigParser()
        hosts = parser.parse_file(str(main_config))
        assert [h.alias for h in hosts] == ["lab-4090", "prod-a100", "github.com"]
        by_alias = {h.alias: h for h in hosts}
        assert by_alias["lab-4090"].source_file_name == "lab.conf"
        assert by_alias["prod-a100"].source_file_name == "prod.conf"


class TestErrorHandling:
    def test_missing_file_raises(self):
        parser = SSHConfigParser()
        try:
            parser.parse_file("/nonexistent/ssh/config/definitely-missing")
        except SSHConfigParseError as exc:
            assert exc.kind == "fileNotFound"
        else:
            raise AssertionError("expected fileNotFound")

    def test_match_block_directives_ignored(self):
        parser = SSHConfigParser()
        config = (
            "Host real-host\n"
            "    HostName 10.0.0.1\n"
            "\n"
            "Match originalhost \"*.example.com\"\n"
            "    HostName ignored.example.com\n"
            "    User ignored_user\n"
        )
        hosts = parser.parse_content(config)
        assert len(hosts) == 1
        assert hosts[0].host_name == "10.0.0.1"
        assert hosts[0].user is None
