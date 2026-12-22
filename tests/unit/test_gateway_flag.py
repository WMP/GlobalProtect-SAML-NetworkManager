"""
Tests for gpclient's --gateway (issue #53, item 1.4).

--gateway=<address of the cached entry> is passed only when preferred-gateway is
an entry, name or address the portal offered before (it is in the cached
gateway-list; the editors store the whole entry "name (address)"); an entry
without an address gives its name. A stale cache makes gpclient fail with
"Cannot find gateway specified", and the service restarts it once without the
option.

The real command is captured: a stand-in for gpclient records argv and stdin.

Run with: make test-unit  (or: python3 -m pytest tests/unit -v)
"""

import asyncio
import json
import logging
import sys

import pytest

# Records argv and the first stdin line (read only with stdin_wait) per launch;
# fails with the upstream error when "not-found" is set: with a --gateway given
# ("flag") or on every launch ("always")
FAKE_GPCLIENT = r'''
import json, sys
args = sys.argv[1:]
import select
stdin_line = ""
if __PROMPT__:
    sys.stdout.write(__PROMPT__)
    sys.stdout.flush()
if __STDIN_WAIT__ and select.select([sys.stdin], [], [], __STDIN_WAIT__)[0]:
    stdin_line = sys.stdin.readline()
with open("__LOG__", "a") as out:
    out.write(json.dumps({"argv": args, "stdin": stdin_line}) + "\n")
if __NOT_FOUND__ == "always" or (
    __NOT_FOUND__ == "flag" and any(a.startswith("--gateway=") for a in args)
):
    message = "Cannot find gateway specified: " + [
        a for a in args if a.startswith("--gateway=")
    ][0][10:]
    if __AS_TEXT__:
        sys.stdout.write("Error: " + message + "\r\n")
    else:  # upstream's error report is a log record
        sys.stdout.write(json.dumps({"timestamp": "t", "level": "ERROR",
            "target": "gpapi::clap", "message": message}) + "\r\n")
    sys.stdout.flush()
    sys.exit(1)
sys.exit(0)
'''

STORED = "gw-a (a.example.com);gw-b (b.example.com)"


def _launches(service_module, monkeypatch, tmp_path, not_found="", as_text=False,
              stdin_wait="0", prompt="", connection=None, **settings):
    """Run gpclient to its end (with restarts); return the recorded launches"""
    log = tmp_path / "launches.jsonl"
    script = tmp_path / "gpclient.py"
    script.write_text(
        FAKE_GPCLIENT.replace("__LOG__", str(log))
        .replace("__NOT_FOUND__", repr(not_found))
        .replace("__AS_TEXT__", repr(as_text))
        .replace("__STDIN_WAIT__", stdin_wait)
        .replace("__PROMPT__", repr(prompt))
    )
    launcher = tmp_path / "gpclient.sh"
    launcher.write_text(f'#!/bin/bash\nexec "{sys.executable}" "{script}" "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setattr(service_module, "GPCLIENT_BINARY", str(launcher))

    plugin = service_module.GpclientVPNPlugin()
    plugin.gateway = "portal.example.com"
    plugin.browser = "/bin/true"
    for name, value in settings.items():
        setattr(plugin, name, value)

    async def run():
        if connection:
            for name in ("_cleanup_stale_gpd0", "_stop_gpclient"):
                monkeypatch.setattr(plugin, name, lambda: asyncio.sleep(0))
            await plugin._do_connect(connection, interactive=True)
            if plugin.profile_task:
                plugin.profile_task.cancel()
        else:
            assert await plugin._start_gpclient()
        while True:
            task = plugin.stdout_monitor_task
            await asyncio.wait_for(asyncio.shield(task), 30)
            if plugin.stdout_monitor_task is task:  # a restart replaces it
                return

    asyncio.run(run())
    lines = log.read_text().splitlines() if log.exists() else []
    return plugin, [json.loads(line) for line in lines]


def _gateway_args(launch):
    return [a for a in launch["argv"] if a.startswith("--gateway")]


class TestGatewayFlag:
    @pytest.mark.parametrize(
        "preferred",
        ["gw-b", "b.example.com", "gw-b (b.example.com)"],  # name, address, whole entry
    )
    def test_passed_when_the_portal_offered_it(
        self, service_module, monkeypatch, tmp_path, preferred
    ):
        _, launches = _launches(
            service_module, monkeypatch, tmp_path,
            preferred_gateway=preferred, _stored_gateway_list=STORED,
        )

        (launch,) = launches
        # always the address of the entry (unique, gpclient matches it)
        assert _gateway_args(launch) == ["--gateway=b.example.com"]
        argv = launch["argv"]
        assert argv.index("connect") < argv.index("--gateway=b.example.com")
        assert argv.index("--gateway=b.example.com") < argv.index("--")

    @pytest.mark.parametrize(
        ("preferred", "stored", "expected"),
        [
            ("Branch (HQ) (hq.example.com)", "Branch (HQ) (hq.example.com)", "hq.example.com"),
            ("hq.example.com", "Branch (HQ) (hq.example.com)", "hq.example.com"),
            ("Branch (HQ)", "Branch (HQ) (hq.example.com)", "hq.example.com"),
            ("US East (a.example.com)", "x (x.example.com);US East (a.example.com)", "a.example.com"),
            # names are not unique: the picked entry decides, by its address
            ("VPN (b.example.com)", "VPN (a.example.com);VPN (b.example.com)", "b.example.com"),
            ("b.example.com", "VPN (a.example.com);VPN (b.example.com)", "b.example.com"),
            # the cache writes "Office, Berlin" as "Office Berlin" (_gateway_entry):
            # the name differs from upstream's, the address does not
            ("Office Berlin (b.example.com)", "Office Berlin (b.example.com)", "b.example.com"),
            ("Office Berlin", "Office Berlin (b.example.com)", "b.example.com"),
            ("plain", "plain", "plain"),  # an entry without an address
            ("gw-b (b.example.com) ", STORED, ""),  # not exact
            ("(b.example.com)", STORED, ""),
            ("gw-b (other.example.com)", STORED, ""),
            # an entry without a name (upstream prints " (address)")
            ("(b.example.com)", "(b.example.com)", "b.example.com"),
            ("b.example.com", "(b.example.com)", "b.example.com"),
            ("gw-b", "(b.example.com)", ""),
        ],
    )
    def test_cached_gateway_arg(self, service_module, preferred, stored, expected):
        plugin = service_module.GpclientVPNPlugin()
        plugin.preferred_gateway = preferred
        plugin._stored_gateway_list = stored
        assert plugin._cached_gateway_arg() == expected

    def test_dropped_flag_gives_nothing(self, service_module):
        plugin = service_module.GpclientVPNPlugin()
        plugin.preferred_gateway = "gw-b"
        plugin._stored_gateway_list = STORED
        plugin._gateway_flag_dropped = True
        assert plugin._cached_gateway_arg() == ""

    @pytest.mark.parametrize(
        "settings",
        [
            dict(preferred_gateway="", _stored_gateway_list=STORED),
            dict(preferred_gateway="gw-c", _stored_gateway_list=STORED),
            dict(preferred_gateway="gw-b", _stored_gateway_list=""),
            dict(preferred_gateway="gw-b", _stored_gateway_list="gw-bb (x.example.com)"),
            # gpclient compares exactly, so the cache must too
            dict(preferred_gateway="GW-B", _stored_gateway_list=STORED),
            dict(preferred_gateway="gw", _stored_gateway_list=STORED),
            dict(preferred_gateway="gw-b (c.example.com)", _stored_gateway_list=STORED),
            dict(preferred_gateway="gw-b", _stored_gateway_list=STORED, as_gateway=True),
            dict(preferred_gateway="gw-b (b.example.com)", _stored_gateway_list=STORED,
                 as_gateway=True),
            dict(preferred_gateway="gw-b", _stored_gateway_list=STORED,
                 _gateway_flag_dropped=True),
        ],
    )
    def test_left_out_otherwise(self, service_module, monkeypatch, tmp_path, settings):
        _, launches = _launches(service_module, monkeypatch, tmp_path, **settings)

        (launch,) = launches
        assert _gateway_args(launch) == []


class TestGatewayNotFoundRestart:
    def test_restarts_once_without_the_flag(
        self, service_module, monkeypatch, tmp_path, caplog
    ):
        with caplog.at_level(logging.WARNING):
            _, launches = _launches(
                service_module, monkeypatch, tmp_path, not_found="flag",
                preferred_gateway="gw-b", _stored_gateway_list=STORED,
            )

        assert [_gateway_args(x) for x in launches] == [["--gateway=b.example.com"], []]
        assert "no longer offered" in caplog.text

    def test_the_error_as_a_plain_line_does_not_restart(
        self, service_module, monkeypatch, tmp_path, dbus_signals
    ):
        # Only a log record counts: a plain line cannot trigger the restart
        _, launches = _launches(
            service_module, monkeypatch, tmp_path, not_found="flag", as_text=True,
            preferred_gateway="gw-b", _stored_gateway_list=STORED,
        )

        assert [_gateway_args(x) for x in launches] == [["--gateway=b.example.com"]]

    def test_a_second_failure_is_not_retried(
        self, service_module, monkeypatch, tmp_path, dbus_signals
    ):
        _, launches = _launches(
            service_module, monkeypatch, tmp_path, not_found="always",
            preferred_gateway="gw-b", _stored_gateway_list=STORED,
        )

        assert len(launches) == 2
        assert ("Failure", service_module.NM_VPN_PLUGIN_FAILURE_CONNECT_FAILED) in (
            dbus_signals
        )

    @pytest.mark.parametrize("disconnect", [True, False])
    def test_a_disconnect_during_the_restart_reports_no_failure(
        self, service_module, monkeypatch, tmp_path, dbus_signals, disconnect
    ):
        calls = []

        async def stop_gpauth(plugin):
            calls.append(1)
            if disconnect and len(calls) == 2:  # the restart's _start_gpclient
                plugin._generation += 1

        monkeypatch.setattr(
            service_module.GpclientVPNPlugin, "_stop_remembered_gpauth", stop_gpauth
        )

        _, launches = _launches(
            service_module, monkeypatch, tmp_path, not_found="flag",
            preferred_gateway="gw-b", _stored_gateway_list=STORED,
        )

        failures = [s for s in dbus_signals if s[0] == "Failure"]
        assert (failures == []) is disconnect
        assert len(launches) == (1 if disconnect else 2)

    def test_no_restart_without_the_flag(self, service_module):
        # No --gateway was passed (not cached), so the error is none of ours
        plugin = service_module.GpclientVPNPlugin()
        plugin.preferred_gateway = "gw-b"
        plugin._stored_gateway_list = ""
        plugin._gateway_not_found_seen = True
        assert asyncio.run(plugin._retry_without_gateway()) is False

    def test_no_restart_for_another_error(self, service_module):
        plugin = service_module.GpclientVPNPlugin()
        plugin.preferred_gateway = "gw-b"
        plugin._stored_gateway_list = STORED
        assert asyncio.run(plugin._retry_without_gateway()) is False

    @pytest.mark.parametrize(
        "line", ["Cannot find gateway specified: gw-b", "Error: Cannot find gateway specified: x"]
    )
    def test_error_regex_matches_upstream_text(self, service_module, line):
        assert service_module.GATEWAY_NOT_FOUND_RE.search(line)

    @pytest.mark.parametrize("line", ["Cannot find gateway", "No gateways available"])
    def test_error_regex_rejects_other_text(self, service_module, line):
        assert not service_module.GATEWAY_NOT_FOUND_RE.search(line)


class TestGatewayNotFoundRestartInDialogMode:
    """A portal may accept a SAML result once: the retry asks the dialog again"""

    OLD = json.dumps({"success": {"username": "u", "preloginCookie": "old-cookie"}},
                     separators=(",", ":"))
    NEW = json.dumps({"success": {"username": "u", "preloginCookie": "new-cookie"}},
                     separators=(",", ":"))

    def _run(self, service_module, monkeypatch, tmp_path, reply, **settings):
        asked = []

        async def request(key, label, banner, extra_hints=()):
            asked.append(key)
            return await reply(plugin_box[0])

        plugin_box = []
        monkeypatch.setattr(
            service_module.GpclientVPNPlugin, "_request_secret_interactive",
            lambda self, *a, **k: request(*a, **k),
        )
        orig = service_module.GpclientVPNPlugin.__init__

        def init(self, *a, **k):
            orig(self, *a, **k)
            plugin_box.append(self)

        monkeypatch.setattr(service_module.GpclientVPNPlugin, "__init__", init)
        plugin, launches = _launches(
            service_module, monkeypatch, tmp_path, not_found="flag", stdin_wait="5",
            preferred_gateway="gw-b", _stored_gateway_list=STORED,
            _interactive=True, **settings,
        )
        return plugin, launches, asked

    def test_the_retry_gets_a_new_result(
        self, service_module, monkeypatch, tmp_path, caplog
    ):
        async def reply(plugin):
            return self.NEW

        with caplog.at_level(logging.INFO):
            _, launches, asked = self._run(
                service_module, monkeypatch, tmp_path, reply,
                _auth_result=self.OLD, _saml_dialog=True,
            )

        assert asked == ["gpauth-result"]
        assert [x["stdin"] for x in launches] == [self.OLD + "\n", self.NEW + "\n"]
        assert [_gateway_args(x) for x in launches] == [["--gateway=b.example.com"], []]
        assert "new-cookie" not in caplog.text

    def test_no_new_result_in_the_service_mode(
        self, service_module, monkeypatch, tmp_path, dbus_signals
    ):
        async def reply(plugin):
            raise AssertionError("the dialog must not be asked")

        _, launches, asked = self._run(
            service_module, monkeypatch, tmp_path, reply, _auth_result=""
        )

        assert asked == []
        assert len(launches) == 2

    def test_a_standard_login_answer_restarts_without_a_result(
        self, service_module, monkeypatch, tmp_path
    ):
        async def reply(plugin):
            return service_module.SAML_RESULT_STANDARD

        plugin, launches, asked = self._run(
            service_module, monkeypatch, tmp_path, reply,
            _auth_result=self.OLD, _saml_dialog=True,
        )

        assert asked == ["gpauth-result"]
        assert [x["stdin"] for x in launches] == [self.OLD + "\n", ""]
        assert plugin._saml_dialog is False

    def test_a_failed_request_fails_the_login_once(
        self, service_module, monkeypatch, tmp_path, dbus_signals
    ):
        async def reply(plugin):
            raise Exception("boom")

        _, launches, _ = self._run(
            service_module, monkeypatch, tmp_path, reply,
            _auth_result=self.OLD, _saml_dialog=True,
        )

        assert len(launches) == 1
        assert [s for s in dbus_signals if s[0] == "Failure"] == [
            ("Failure", service_module.NM_VPN_PLUGIN_FAILURE_LOGIN_FAILED)
        ]

    @pytest.mark.parametrize("answer", ["result", "error"])
    def test_a_disconnect_during_the_request_restarts_nothing(
        self, service_module, monkeypatch, tmp_path, dbus_signals, answer
    ):
        async def reply(plugin):
            plugin._generation += 1  # what Disconnect() does
            if answer == "error":
                raise Exception("the dialog went away")
            return self.NEW

        _, launches, _ = self._run(
            service_module, monkeypatch, tmp_path, reply,
            _auth_result=self.OLD, _saml_dialog=True,
        )

        assert len(launches) == 1
        assert [s for s in dbus_signals if s[0] == "Failure"] == []


class TestStoredPasswordAtThePrompt:
    """No --passwd-on-stdin (it fed the password to the next prompt of a SAML
    login): the stored password is typed only when gpclient asks for it.
    These go through the real Connect path (_do_connect)."""

    CONNECTION = {"vpn": {
        "data": {"gateway": "portal.example.com", "auth-mode": "credentials",
                 "username": "user"},
        "secrets": {"password": "s3cr3t-pw"},
    }}

    def test_nothing_is_written_before_a_prompt(
        self, service_module, monkeypatch, tmp_path
    ):
        _, launches = _launches(
            service_module, monkeypatch, tmp_path, stdin_wait="0.5",
            connection=self.CONNECTION,
        )

        (launch,) = launches
        assert "--passwd-on-stdin" not in launch["argv"]
        assert "--user=user" in launch["argv"]
        assert launch["stdin"] == ""  # no input queued at spawn

    def test_typed_at_the_password_prompt(
        self, service_module, monkeypatch, tmp_path
    ):
        _, launches = _launches(
            service_module, monkeypatch, tmp_path, stdin_wait="5",
            prompt="? Password: ", connection=self.CONNECTION,
        )

        (launch,) = launches
        assert "--passwd-on-stdin" not in launch["argv"]
        assert launch["stdin"] == "s3cr3t-pw\n"
