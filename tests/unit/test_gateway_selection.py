"""
Unit tests for gateway selection and browser resolution in the nm-gpclient
service (issue #7: portal addresses, gateway lists, browsers that never opened).

Run with: make test-unit  (or: python3 -m pytest tests/unit -v)
"""

import asyncio

import pytest

# A single-page gateway list as inquire renders it: the question, one line per
# option (marker, space, value; '>' marks the cursor) and the help footer. Every
# line is terminated, so nothing is left in the output tail.
SINGLE_PAGE = [
    "[2026-07-20T12:44:26Z INFO  gpapi::portal::config] Retrieve the portal config",
    "? Which gateway do you want to connect to?",
    "> gw-warsaw (gw1.example.com)",
    "  gw-frankfurt (gw2.example.com)",
    "  gw-london (gw3.example.com)",
    "[↑↓ to move, enter to select, type to filter]",
]

# More entries than inquire's page size: the edge row carries a scroll marker
PAGED = [
    "? Which gateway do you want to connect to?",
    "> gw-01 (gw01.example.com)",
    "  gw-02 (gw02.example.com)",
    "  gw-03 (gw03.example.com)",
    "  gw-04 (gw04.example.com)",
    "  gw-05 (gw05.example.com)",
    "  gw-06 (gw06.example.com)",
    "v gw-07 (gw07.example.com)",
    "[↑↓ to move, enter to select, type to filter]",
]


def frame_with_cursor(options, cursor, more=False):
    """Build a detected-frame dict the way detect_select_prompt() would"""
    return {
        "message": "Which gateway do you want to connect to?",
        "options": list(options),
        "cursor": cursor,
        "more": more,
    }


def make_plugin(service_module, preferred="", sent=None):
    plugin = service_module.GpclientVPNPlugin()
    plugin.preferred_gateway = preferred
    if sent is not None:
        plugin._write_keys = lambda data, description: sent.append(data)
    return plugin


class TestDetectSelectPrompt:
    def test_single_page_frame(self, service_module):
        frame = service_module.detect_select_prompt(SINGLE_PAGE)
        assert frame["message"] == "Which gateway do you want to connect to?"
        assert frame["options"] == [
            "gw-warsaw (gw1.example.com)",
            "gw-frankfurt (gw2.example.com)",
            "gw-london (gw3.example.com)",
        ]
        assert frame["cursor"] == 0
        assert frame["more"] is False

    def test_scroll_marker_means_more_entries(self, service_module):
        frame = service_module.detect_select_prompt(PAGED)
        assert frame["more"] is True
        assert len(frame["options"]) == 7
        # The scroll-marked row is still an option
        assert frame["options"][-1] == "gw-07 (gw07.example.com)"

    def test_cursor_is_tracked(self, service_module):
        lines = [
            "? Which gateway do you want to connect to?",
            "  gw-warsaw (gw1.example.com)",
            "> gw-frankfurt (gw2.example.com)",
            "[↑↓ to move, enter to select, type to filter]",
        ]
        frame = service_module.detect_select_prompt(lines)
        assert frame["cursor"] == 1

    def test_option_name_starting_like_a_marker_is_kept(self, service_module):
        # 'v'/'^'/'>' as the first letter of a gateway name must not be eaten:
        # only a marker in column 0 followed by a space is a marker
        lines = [
            "? Which gateway do you want to connect to?",
            "> vpn-central (gwv.example.com)",
            "  ^caret-name (gwc.example.com)",
            "[↑↓ to move, enter to select, type to filter]",
        ]
        frame = service_module.detect_select_prompt(lines)
        assert frame["options"] == [
            "vpn-central (gwv.example.com)",
            "^caret-name (gwc.example.com)",
        ]
        assert frame["more"] is False

    def test_only_the_latest_frame_is_used(self, service_module):
        # A redraw appends a second frame; the newest one wins
        frame = service_module.detect_select_prompt(
            SINGLE_PAGE
            + [
                "? Which gateway do you want to connect to?",
                "  gw-warsaw (gw1.example.com)",
                "> gw-frankfurt (gw2.example.com)",
                "  gw-london (gw3.example.com)",
                "[↑↓ to move, enter to select, type to filter]",
            ]
        )
        assert frame["cursor"] == 1

    def test_regular_output_is_not_a_frame(self, service_module):
        assert service_module.detect_select_prompt(SINGLE_PAGE[:1]) is None
        assert service_module.detect_select_prompt([]) is None

    def test_frame_without_a_highlighted_entry_is_not_a_frame(self, service_module):
        # A Select always highlights one entry: this is a frame caught in the
        # middle of a redraw (issue #25)
        lines = [
            "? Which gateway do you want to connect to?",
            "  gw-a (a.example.com)",
            "  gw-b (b.example.com)",
            "[↑↓ to move, enter to select, type to filter]",
        ]
        assert service_module.detect_select_prompt(lines) is None

    def test_help_footer_without_question_is_not_a_frame(self, service_module):
        assert (
            service_module.detect_select_prompt(
                ["some output", "[↑↓ to move, enter to select]"]
            )
            is None
        )

    def test_text_prompt_is_not_a_list_frame(self, service_module):
        # The RSA/username flow must keep going through detect_prompt()
        assert (
            service_module.detect_select_prompt(
                ["Please enter RSA token (Portal: vpn.example.com)", "? Username: "]
            )
            is None
        )


class TestGatewayQuestionIsNotAUsername:
    """Regression for the misclassification the list prompt used to cause."""

    def test_question_never_reaches_the_text_prompt_path(self, service_module):
        # The frame ends with a terminated help line, so the tail is empty and
        # detect_prompt() sees nothing to answer
        scanner = service_module.OutputScanner()
        scanner.feed("\r\n".join(SINGLE_PAGE) + "\r\n")
        assert scanner.tail == ""
        assert service_module.detect_prompt(scanner.tail) is None


class TestPickGateway:
    OPTIONS = [
        "gw-warsaw (gw1.example.com)",
        "gw-frankfurt (gw2.example.com)",
        "gw-london (gw3.example.com)",
    ]

    def test_empty_preference_takes_the_first(self, service_module):
        assert service_module.pick_gateway(self.OPTIONS, "") == self.OPTIONS[0]

    def test_exact_entry(self, service_module):
        assert (
            service_module.pick_gateway(self.OPTIONS, "gw-london (gw3.example.com)")
            == self.OPTIONS[2]
        )

    def test_by_name(self, service_module):
        assert (
            service_module.pick_gateway(self.OPTIONS, "gw-frankfurt") == self.OPTIONS[1]
        )

    def test_by_host(self, service_module):
        assert (
            service_module.pick_gateway(self.OPTIONS, "gw3.example.com")
            == self.OPTIONS[2]
        )

    def test_case_insensitive(self, service_module):
        assert service_module.pick_gateway(self.OPTIONS, "GW-WARSAW") == self.OPTIONS[0]

    def test_exact_name_wins_over_substring(self, service_module):
        options = ["gw-1 (a.example.com)", "gw-10 (b.example.com)"]
        # "gw-10" appears in no other name, "gw-1" must not grab it
        assert service_module.pick_gateway(options, "gw-10") == options[1]

    def test_unknown_gateway(self, service_module):
        assert service_module.pick_gateway(self.OPTIONS, "gw-tokyo") is None

    @pytest.mark.parametrize("preferred", ["", "x", "  ", None])
    def test_no_options_means_no_gateway(self, service_module, preferred):
        assert service_module.pick_gateway([], preferred) is None

    def test_whitespace_preference_takes_the_first(self, service_module):
        assert service_module.pick_gateway(self.OPTIONS, "   ") == self.OPTIONS[0]

    def test_substring_fallback_is_kept(self, service_module):
        # Design decision: with no exact name/host match a substring wins
        options = ["gw-10 (b.example.com)", "gw-20 (c.example.com)"]
        assert service_module.pick_gateway(options, "gw-1") == options[0]

    def test_exact_match_after_a_substring_match_wins(self, service_module):
        options = ["gw-10 (b.example.com)", "gw-1 (a.example.com)"]
        assert service_module.pick_gateway(options, "gw-1") == options[1]


class TestPickGatewayTiers:
    """Three tiers: the whole entry, then name/host, then a substring"""

    def test_whole_entry_wins_over_a_host_match_of_an_earlier_option(
        self, service_module
    ):
        # The host of the first option equals the preference, but the second
        # option IS the preference
        options = ["x (a.example.com)", "a.example.com"]
        assert service_module.pick_gateway(options, "a.example.com") == options[1]

    def test_whole_entry_is_case_insensitive(self, service_module):
        options = ["x (a.example.com)", "A.Example.COM"]
        assert service_module.pick_gateway(options, "a.example.com") == options[1]

    def test_name_or_host_match_wins_over_a_substring(self, service_module):
        options = ["gw-10 (a.example.com)", "gw-1 (b.example.com)"]
        assert service_module.pick_gateway(options, "gw-1") == options[1]

    def test_without_a_whole_entry_the_first_name_or_host_match_is_taken(
        self, service_module
    ):
        # Counterpart: no whole entry is the preference, so the order of the
        # options decides between the name/host matches
        options = ["x (a.example.com)", "a.example.com (y)"]
        assert service_module.pick_gateway(options, "a.example.com") == options[0]


class TestPickGatewayUsesGatewayMatches:
    """There is one definition of "matches the preferred gateway":
    gateway_matches(), exact tiers (substring=False) before the substring one."""

    OPTIONS = ["a (a.example.com)", "b (b.example.com)", "c (c.example.com)"]

    def test_exact_tier_is_asked_first_and_wins(self, service_module, monkeypatch):
        calls = []

        def fake(preferred, option, substring=True):
            calls.append(substring)
            return option == self.OPTIONS[2] if not substring else True

        monkeypatch.setattr(service_module, "gateway_matches", fake)

        assert service_module.pick_gateway(self.OPTIONS, "x") == self.OPTIONS[2]
        # Every option was offered to the exact tier before any substring one
        assert calls == [False, False, False]

    def test_substring_tier_is_the_fallback(self, service_module, monkeypatch):
        def fake(preferred, option, substring=True):
            return substring and option == self.OPTIONS[1]

        monkeypatch.setattr(service_module, "gateway_matches", fake)

        assert service_module.pick_gateway(self.OPTIONS, "x") == self.OPTIONS[1]

    def test_no_tier_matching_means_no_gateway(self, service_module, monkeypatch):
        monkeypatch.setattr(
            service_module, "gateway_matches", lambda *args, **kwargs: False
        )

        assert service_module.pick_gateway(self.OPTIONS, "x") is None


class TestAnswerGatewayList:
    def _run(self, plugin, frame):
        # A paged list is walked here as when reading it failed (reading the
        # pages has its own tests, in TestCollectGatewayPages)
        async def unread(first):
            return first, None

        plugin._collect_gateway_pages = unread
        asyncio.run(plugin._handle_select_prompt(frame))

    def test_no_preference_selects_the_first_proposal(self, service_module):
        sent = []
        plugin = make_plugin(service_module, preferred="", sent=sent)
        plugin._press_list_down = lambda previous: (_ for _ in ()).throw(
            AssertionError("must not walk the list")
        )

        self._run(plugin, service_module.detect_select_prompt(SINGLE_PAGE))

        assert sent == [service_module.KEY_ENTER]

    def test_preferred_gateway_is_reached_with_down_keys(self, service_module):
        sent = []
        plugin = make_plugin(service_module, preferred="gw-london", sent=sent)

        options = service_module.detect_select_prompt(SINGLE_PAGE)["options"]
        moves = [frame_with_cursor(options, 1), frame_with_cursor(options, 2)]

        async def fake_down(previous):
            return moves.pop(0)

        plugin._press_list_down = fake_down
        self._run(plugin, service_module.detect_select_prompt(SINGLE_PAGE))

        # Two moves down to the third entry, then confirm
        assert sent == [service_module.KEY_ENTER]
        assert moves == []

    def test_unavailable_preference_falls_back_to_first(self, service_module):
        sent = []
        plugin = make_plugin(service_module, preferred="gw-tokyo", sent=sent)
        plugin._press_list_down = lambda previous: (_ for _ in ()).throw(
            AssertionError("must not walk a fully visible list")
        )

        self._run(plugin, service_module.detect_select_prompt(SINGLE_PAGE))

        assert sent == [service_module.KEY_ENTER]
        # The user's setting must survive the fallback
        assert plugin.preferred_gateway == "gw-tokyo"

    def test_paged_list_is_walked_and_wraps_back(self, service_module):
        sent = []
        plugin = make_plugin(service_module, preferred="gw-99", sent=sent)

        frame = service_module.detect_select_prompt(PAGED)
        options = frame["options"]
        # Walk through every entry and come back to the starting one
        moves = [
            frame_with_cursor(options, index, more=True)
            for index in list(range(1, len(options))) + [0]
        ]

        async def fake_down(previous):
            return moves.pop(0)

        plugin._press_list_down = fake_down
        self._run(plugin, frame)

        # One Enter after the wrap-around, i.e. the first proposal
        assert sent == [service_module.KEY_ENTER]
        assert moves == []

    @staticmethod
    def _walk(plugin, options, cursors, sent):
        """Drive the walk: `cursors` are the positions after each Down key.

        `sent` records (key, entry under the cursor when it was sent).
        """
        position = []
        moves = [frame_with_cursor(options, c, more=True) for c in cursors]

        async def fake_down(previous):
            frame = moves.pop(0)
            position.append(frame["options"][frame["cursor"]])
            return frame

        plugin._press_list_down = fake_down
        plugin._write_keys = lambda data, description: sent.append(
            (data, position[-1] if position else options[0])
        )
        return moves

    def test_paged_list_finds_the_preferred_gateway_after_walking(
        self, service_module
    ):
        sent = []
        plugin = make_plugin(service_module, preferred="gw-05")
        frame = service_module.detect_select_prompt(PAGED)
        options = frame["options"]
        moves = self._walk(plugin, options, [1, 2, 3, 4], sent)

        self._run(plugin, frame)

        assert sent == [(service_module.KEY_ENTER, "gw-05 (gw05.example.com)")]
        assert moves == []

    def test_paged_list_exact_match_beats_an_earlier_substring_match(
        self, service_module
    ):
        # "gw-1" is a substring of "gw-10", which comes first - the entry that
        # is really called gw-1 must still win while walking the pages
        sent = []
        plugin = make_plugin(service_module, preferred="gw-1")
        options = [
            "gw-10 (a.example.com)",
            "gw-11 (b.example.com)",
            "gw-1 (c.example.com)",
            "gw-12 (d.example.com)",
        ]
        frame = frame_with_cursor(options, 0, more=True)
        moves = self._walk(plugin, options, [1, 2], sent)

        self._run(plugin, frame)

        assert sent == [(service_module.KEY_ENTER, "gw-1 (c.example.com)")]
        assert moves == []

    def test_paged_list_exact_host_match_beats_an_earlier_substring_match(
        self, service_module
    ):
        sent = []
        plugin = make_plugin(service_module, preferred="a.example.com")
        options = [
            "gw-x (aa.example.com)",
            "gw-y (a.example.com)",
        ]
        frame = frame_with_cursor(options, 0, more=True)
        moves = self._walk(plugin, options, [1], sent)

        self._run(plugin, frame)

        assert sent == [(service_module.KEY_ENTER, "gw-y (a.example.com)")]
        assert moves == []

    def test_paged_list_falls_back_to_the_substring_match_without_exact(
        self, service_module
    ):
        # No entry is called gw-1: the substring match is kept as the fallback
        # (as for a list that fits on one page), not the first proposal
        sent = []
        plugin = make_plugin(service_module, preferred="gw-1")
        options = [
            "gw-20 (a.example.com)",
            "gw-10 (b.example.com)",
            "gw-30 (c.example.com)",
        ]
        frame = frame_with_cursor(options, 0, more=True)
        # Down x3 wraps back to the start, then one more to the fallback
        moves = self._walk(plugin, options, [1, 2, 0, 1], sent)

        self._run(plugin, frame)

        assert sent == [(service_module.KEY_ENTER, "gw-10 (b.example.com)")]
        assert moves == []

    def test_paged_list_substring_match_at_the_start_is_selected_after_wrap(
        self, service_module
    ):
        sent = []
        plugin = make_plugin(service_module, preferred="gw-1")
        options = ["gw-10 (a.example.com)", "gw-20 (b.example.com)"]
        frame = frame_with_cursor(options, 0, more=True)
        moves = self._walk(plugin, options, [1, 0], sent)

        self._run(plugin, frame)

        assert sent == [(service_module.KEY_ENTER, "gw-10 (a.example.com)")]
        assert moves == []

    @staticmethod
    def _long_list(plugin, options):
        """A paged list of `options` that wraps like inquire's; returns what
        the walk did: Down keys pressed and the entry under the cursor at Enter"""
        state = {"cursor": 0, "downs": 0, "selected": []}

        async def fake_down(previous):
            state["cursor"] = (state["cursor"] + 1) % len(options)
            state["downs"] += 1
            return frame_with_cursor(options, state["cursor"], more=True)

        plugin._press_list_down = fake_down
        plugin._write_keys = lambda data, description: state["selected"].append(
            options[state["cursor"]]
        )
        return state

    @staticmethod
    def _gateways(count):
        return [f"gw-{n:03d} (gw{n:03d}.example.com)" for n in range(count)]

    def test_long_list_substring_match_is_found_within_two_laps(self, service_module):
        # Only a substring hit, 60 entries in, on a list of 150: the first lap
        # (150 Downs) plus the way back to the hit (60) is 210 Downs - more
        # than SELECT_MAX_STEPS, which must bound the first lap only
        options = self._gateways(150)
        options[60] = "gw-frankfurt (fra.example.com)"
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == ["gw-frankfurt (fra.example.com)"]
        assert state["downs"] == 150 + 60
        assert state["downs"] < 2 * 150

    def test_long_list_exact_match_after_a_substring_hit_wins(self, service_module):
        options = self._gateways(150)
        options[60] = "gw-frankfurt-old (fra-old.example.com)"
        options[100] = "frankfurt (fra.example.com)"
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == ["frankfurt (fra.example.com)"]
        assert state["downs"] == 100  # no second lap

    def test_long_list_without_any_match_selects_the_first_proposal(
        self, service_module
    ):
        options = self._gateways(150)
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == [options[0]]
        assert state["downs"] == 150  # one lap, back at the start

    def test_endless_list_gives_up_after_the_step_limit(self, service_module):
        # The first lap is longer than SELECT_MAX_STEPS
        options = self._gateways(500)
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["downs"] == service_module.SELECT_MAX_STEPS
        assert len(state["selected"]) == 1

    def test_long_list_substring_hit_beyond_the_step_limit_is_still_selected(
        self, service_module
    ):
        # 250 entries, only a substring hit at 5: the first lap is cut off at
        # SELECT_MAX_STEPS, but the hit is known by name, so the walk carries
        # on to it (down to the wrap-around and 5 more) instead of selecting
        # whatever is under the cursor at step 200
        options = self._gateways(250)
        options[5] = "gw-frankfurt (fra.example.com)"
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == ["gw-frankfurt (fra.example.com)"]
        assert state["downs"] == 250 + 5

    def test_long_list_without_a_substring_hit_still_gives_up_at_the_limit(
        self, service_module
    ):
        # Counterpart: nothing to walk back to, so the limit applies as before
        options = self._gateways(250)
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["downs"] == service_module.SELECT_MAX_STEPS
        assert state["selected"] == [options[service_module.SELECT_MAX_STEPS]]

    def test_walk_to_a_substring_hit_has_its_own_step_limit(self, service_module):
        # The hit is 505 Downs away on a list of 500: beyond the extra budget
        options = self._gateways(500)
        options[5] = "gw-frankfurt (fra.example.com)"
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        limit = service_module.SELECT_MAX_STEPS
        assert state["downs"] == 2 * limit
        assert state["selected"] == [options[2 * limit]]  # gave up where it was

    def test_exact_match_seen_while_homing_wins(self, service_module):
        # 320 entries: the substring hit "gw-10" at 5, the entry really called
        # "gw-1" at 250. The first lap is cut off at SELECT_MAX_STEPS (200),
        # before the exact one, and the walk goes on to the substring hit -
        # through 250, where the exact match must be taken.
        options = self._gateways(320)
        options[5] = "gw-10 (a.example.com)"
        options[250] = "gw-1 (b.example.com)"
        plugin = make_plugin(service_module, preferred="gw-1")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == ["gw-1 (b.example.com)"]
        assert state["downs"] == 250

    def test_homing_without_an_exact_match_still_ends_at_the_substring_hit(
        self, service_module
    ):
        # Counterpart: no entry is called gw-1, so the walk homes in on gw-10
        options = self._gateways(320)
        options[5] = "gw-10 (a.example.com)"
        options[250] = "gw-12 (b.example.com)"
        plugin = make_plugin(service_module, preferred="gw-1")
        state = self._long_list(plugin, options)

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == ["gw-10 (a.example.com)"]
        assert state["downs"] == 320 + 5

    def test_exact_match_seen_while_homing_after_a_lap_wins(self, service_module):
        # The list changes under the walk: the exact entry appears only once
        # the walk is already on its way back to the substring hit
        options = self._gateways(150)
        options[5] = "gw-10 (a.example.com)"
        plugin = make_plugin(service_module, preferred="gw-1")
        state = self._long_list(plugin, options)
        real_down = plugin._press_list_down

        async def changing_down(previous):
            frame = await real_down(previous)
            if state["downs"] == 152:  # lapped at 150, now at entry 2
                options[3] = "gw-1 (b.example.com)"
                return frame_with_cursor(options, state["cursor"], more=True)
            return frame

        plugin._press_list_down = changing_down

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == ["gw-1 (b.example.com)"]
        assert state["downs"] == 153

    def test_walk_back_goes_by_name_not_by_counting_downs(self, service_module):
        # A redraw that skips an entry (or a list that changes length) must not
        # throw a counted return trip off: the hit is found by its name
        options = self._gateways(150)
        options[60] = "gw-frankfurt (fra.example.com)"
        plugin = make_plugin(service_module, preferred="frankfurt")
        state = self._long_list(plugin, options)
        real_down = plugin._press_list_down
        skipped = []

        async def skipping_down(previous):
            frame = await real_down(previous)
            if not skipped and state["downs"] == 155:
                # one Down moved the cursor two entries
                skipped.append(True)
                state["cursor"] = (state["cursor"] + 1) % len(options)
                return frame_with_cursor(options, state["cursor"], more=True)
            return frame

        plugin._press_list_down = skipping_down

        self._run(plugin, frame_with_cursor(options[:7], 0, more=True))

        assert state["selected"] == ["gw-frankfurt (fra.example.com)"]

    def test_stalled_redraw_still_confirms(self, service_module):
        sent = []
        plugin = make_plugin(service_module, preferred="gw-london", sent=sent)

        async def no_redraw(previous):
            return None

        plugin._press_list_down = no_redraw
        self._run(plugin, service_module.detect_select_prompt(SINGLE_PAGE))

        assert sent == [service_module.KEY_ENTER]

    def test_answered_frame_is_not_answered_twice(self, service_module):
        sent = []
        plugin = make_plugin(service_module, preferred="", sent=sent)
        frame = service_module.detect_select_prompt(SINGLE_PAGE)

        self._run(plugin, frame)
        assert plugin._answered_select == frame["message"]

        plugin._screen.feed("\r\n".join(SINGLE_PAGE) + "\r\n")
        plugin._schedule_prompt_check()
        assert plugin._prompt_task is None


class TestGatewayListCache:
    def test_options_are_recorded_once(self, service_module):
        plugin = service_module.GpclientVPNPlugin()
        plugin._record_gateways(["gw-a (a.example.com)", "gw-a (a.example.com)"])
        assert plugin._gateway_list == ["gw-a (a.example.com)"]

    def test_separators_are_stripped_from_entries(self, service_module):
        # nmcli splits +vpn.data values on commas and ';' separates our entries
        plugin = service_module.GpclientVPNPlugin()
        plugin._record_gateways(["gw-a, extra (a.example.com)", "gw-b; x (b.example.com)"])
        assert plugin._gateway_list == [
            "gw-a extra (a.example.com)",
            "gw-b x (b.example.com)",
        ]

    def test_entries_are_appended_once_and_sanitized(self, service_module):
        plugin = service_module.GpclientVPNPlugin()
        entries = ["gw-a (a.example.com)"]
        plugin._append_entries(
            entries, ["gw-a (a.example.com)", "gw-b, x (b.example.com)", ",", ""]
        )
        plugin._append_entries(entries, ["gw-b x (b.example.com)"])
        assert entries == ["gw-a (a.example.com)", "gw-b x (b.example.com)"]
        assert plugin._gateway_list == []

    @pytest.mark.parametrize(
        "options", [[","], [";"], ["  "], [", ;"], [",", ";", "  ", ", ;"], [""]]
    )
    def test_record_gateways_skips_entries_empty_after_sanitizing(
        self, service_module, options
    ):
        plugin = service_module.GpclientVPNPlugin()
        plugin._record_gateways(options)
        assert plugin._gateway_list == []

    def test_chosen_gateway_line_is_harvested(self, service_module):
        line = (
            "[2026-05-20T11:58:37Z INFO  gpclient::connect] Connecting to the only "
            "available gateway: gp-gw-ext-b2b (vpn.example.com)"
        )
        match = service_module.GATEWAY_CHOSEN_RE.search(line)
        assert match.group("gateway") == "gp-gw-ext-b2b (vpn.example.com)"

    def test_selected_gateway_line_is_harvested(self, service_module):
        line = (
            "[2026-05-20T11:58:37Z INFO  gpclient::connect] Connecting to the "
            "selected gateway: gw-london (gw3.example.com)"
        )
        match = service_module.GATEWAY_CHOSEN_RE.search(line)
        assert match.group("gateway") == "gw-london (gw3.example.com)"

    @pytest.mark.parametrize(
        "line",
        [
            "Connecting to gateway: gw-a (a.example.com)",
            "Connecting to the selected gateway:",  # no name
            "Connecting to the only available gateway:",
            "Cannot find gateway specified",
            "Connecting to the first gateway: gw-a (a.example.com)",
            "",
        ],
    )
    def test_gateway_chosen_regex_rejects_other_lines(self, service_module, line):
        assert service_module.GATEWAY_CHOSEN_RE.search(line) is None

    def test_unchanged_list_does_not_touch_the_profile(self, service_module, monkeypatch):
        plugin = service_module.GpclientVPNPlugin()
        plugin._connection_uuid = "1234"
        plugin._gateway_list = ["gw-a (a.example.com)"]
        plugin._stored_gateway_list = "gw-a (a.example.com)"

        calls = []
        # _update_profile swallows errors: record the call instead of raising
        monkeypatch.setattr(
            service_module.NmSettingsInterface,
            "new_proxy",
            lambda *args, **kwargs: calls.append(args),
            raising=False,
        )
        asyncio.run(plugin._persist_gateway_list())

        assert calls == []

    def test_nothing_is_written_without_a_uuid(self, service_module, monkeypatch):
        plugin = service_module.GpclientVPNPlugin()
        plugin._gateway_list = ["gw-a (a.example.com)"]

        calls = []
        # _update_profile swallows errors: record the call instead of raising
        monkeypatch.setattr(
            service_module.NmSettingsInterface,
            "new_proxy",
            lambda *args, **kwargs: calls.append(args),
            raising=False,
        )
        asyncio.run(plugin._persist_gateway_list())

        assert calls == []


class TestPortalFallback:
    """gpclient makes up "<portal> (<portal>)" for a portal config without
    gateways (upstream PortalPolicy::select_gateways)."""

    @pytest.mark.parametrize(
        "entry, server",
        [
            ("vpn.example.com (vpn.example.com)", "vpn.example.com"),
            ("vpn.example.com (vpn.example.com)", "https://VPN.Example.com/"),
            ("vpn.example.com (vpn.example.com)", "vpn.example.com:443/global-protect"),
            ("vpn.example.com (vpn.example.com)", "http://vpn.example.com"),
            ("vpn.example.com (vpn.example.com)", "http://vpn.example.com:80"),
            ("vpn.example.com:8443 (vpn.example.com:8443)", "vpn.example.com:8443/"),
            ("[2001:db8::1] ([2001:db8::1])", "[2001:db8::1]"),
            ("xn--bcher-kva.example (xn--bcher-kva.example)", "b\u00fccher.example"),
        ],
    )
    def test_the_portal_itself_is_the_fallback(self, service_module, entry, server):
        assert service_module.is_portal_fallback(entry, server)

    @pytest.mark.parametrize(
        "entry, server",
        [
            ("gw-a (a.example.com)", "vpn.example.com"),
            ("gw-a (vpn.example.com)", "vpn.example.com"),  # its own name
            ("vpn.example.com (a.example.com)", "vpn.example.com"),
            ("a.example.com (a.example.com)", "vpn.example.com"),
            ("vpn.example.com (vpn.example.com)", "vpn.example.com:8443"),
            ("vpn.example.com (vpn.example.com)", ""),
            ("vpn.example.com (vpn.example.com)", "vpn.example.com:99999"),
            ("vpn.example.com", "vpn.example.com"),
            ("", ""),
        ],
    )
    def test_a_real_gateway_is_not_the_fallback(self, service_module, entry, server):
        assert not service_module.is_portal_fallback(entry, server)


def names(count):
    return [f"gw-{n:03d} (gw{n:03d}.example.com)" for n in range(count)]


def page_start(cursor, count, page):
    """The first visible row of inquire's paginate(): the cursor is in the
    middle row except near the ends"""
    half = page // 2
    if cursor < half:
        return 0
    if count - cursor - 1 < half:
        return count - page
    return cursor - half


class TestCollectGatewayPages:
    """A paged list is read with PageDown; Down wrapping back to the first page
    marks its end (issue #25)."""

    GATEWAYS = names(20)

    def _plugin(
        self, service_module, preferred, gateways=None, page=7,
        stall_page_after=None, freeze_after_pages=None, stall_down=False,
        no_home=False, stored="",
    ):
        """A plugin on a fake inquire list: Down wraps, PageDown clamps, Home
        goes to the first entry; no redraw when the highlighted entry stays.

        stall_page_after: PageDown is ignored after that many
        freeze_after_pages: every key is ignored after that many PageDowns
        """
        options = self.GATEWAYS if gateways is None else gateways
        plugin = make_plugin(service_module, preferred=preferred)
        plugin._stored_gateway_list = stored
        state = {
            "cursor": 0, "selected": [], "down": 0, "pagedown": 0, "home": 0,
        }
        keys = service_module

        def frame():
            start = page_start(state["cursor"], len(options), page)
            return frame_with_cursor(
                options[start : start + page], state["cursor"] - start, more=True
            )

        def move_to(new):
            old, state["cursor"] = state["cursor"], new
            return frame() if options[new] != options[old] else None

        async def press(previous, key, what):
            name = {
                keys.KEY_DOWN: "down",
                keys.KEY_PAGE_DOWN: "pagedown",
                keys.KEY_HOME: "home",
            }[key]
            state[name] += 1
            if freeze_after_pages is not None and (
                state["pagedown"] > freeze_after_pages
            ):
                return None
            if name == "down":
                if stall_down:
                    return None
                return move_to((state["cursor"] + 1) % len(options))
            if name == "pagedown":
                if stall_page_after is not None and (
                    state["pagedown"] > stall_page_after
                ):
                    return None
                return move_to(min(state["cursor"] + page, len(options) - 1))
            return None if no_home else move_to(0)

        plugin._press_list_key = press
        plugin._write_keys = lambda data, description: state["selected"].append(
            options[state["cursor"]]
        )
        state["frame"] = frame
        return plugin, state

    def _run(self, plugin, state):
        asyncio.run(plugin._handle_select_prompt(state["frame"]()))

    @pytest.mark.parametrize("count, page", [
        (8, 7), (14, 7), (15, 7), (20, 7), (60, 7), (250, 7), (600, 7),
        (3, 2), (8, 2), (15, 2), (300, 2), (5, 1),
    ])
    def test_the_list_is_read_to_the_end(self, service_module, count, page):
        gateways = names(count)
        plugin, state = self._plugin(
            service_module, "", gateways=gateways, page=page,
            stored="gw-old (old.example.com)",
        )

        self._run(plugin, state)

        # The dropped gateway is not part of the whole list
        assert plugin._lap_entries == gateways
        assert state["selected"] == [gateways[0]]
        # The wrap leaves the cursor on the first proposal: no Home
        assert state["home"] == 0

    @pytest.mark.parametrize("count", [8, 20, 250])
    def test_a_list_cut_short_is_not_read_to_the_end(self, service_module, count):
        # Counterpart: gpclient freezes on the first page
        gateways = names(count)
        plugin, state = self._plugin(
            service_module, "", gateways=gateways, freeze_after_pages=0
        )

        self._run(plugin, state)

        assert plugin._lap_entries == []
        assert plugin._gateway_list == gateways[:7]
        # One PageDown and one Down without a redraw, nothing more
        assert (state["pagedown"], state["down"]) == (1, 1)

    @pytest.mark.parametrize(
        "preferred, expected",
        [
            ("gw-003", 3),
            ("gw-000", 0),  # the reported case: on the first page
            ("gw-014", 14),  # on a later page
            ("gw-019", 19),
            ("gw-01", 10),  # substring only: the first one that contains it
            ("gw-tokyo", 0),  # not offered: the first proposal, no lap
            ("", 0),
        ],
    )
    def test_the_gateway_is_chosen_from_the_whole_list(
        self, service_module, preferred, expected
    ):
        plugin, state = self._plugin(service_module, preferred)

        self._run(plugin, state)

        assert state["selected"] == [self.GATEWAYS[expected]]
        # One Down found the end, then only the way to the gateway
        assert (state["pagedown"], state["down"], state["home"]) == (
            3, 1 + expected, 0,
        )
        assert plugin._lap_entries == self.GATEWAYS

    def test_nothing_is_selected_while_paging(self, service_module):
        plugin, state = self._plugin(service_module, "gw-000")
        cursors = []
        original = plugin._write_keys
        plugin._write_keys = lambda data, description: (
            cursors.append(state["cursor"]),
            original(data, description),
        )

        self._run(plugin, state)

        # Enter goes out once, with the cursor on the first proposal
        assert cursors == [0]

    @pytest.mark.parametrize("stall", [0, 1, 2])
    @pytest.mark.parametrize("preferred, expected", [("gw-003", 3), ("", 0)])
    def test_stuck_page_down_is_not_complete_and_still_selects_right(
        self, service_module, stall, preferred, expected
    ):
        plugin, state = self._plugin(
            service_module, preferred, stall_page_after=stall
        )

        self._run(plugin, state)

        assert plugin._lap_entries == []
        assert state["selected"] == [self.GATEWAYS[expected]]
        # Given up on the second PageDown without a redraw
        assert state["pagedown"] == stall + 2
        assert state["home"] == 1

    @pytest.mark.parametrize("stall", [1, 2])
    def test_frozen_after_some_pages_is_not_complete(self, service_module, stall):
        plugin, state = self._plugin(
            service_module, "", freeze_after_pages=stall,
            stored="gw-old (old.example.com)",
        )

        self._run(plugin, state)

        assert plugin._lap_entries == []
        assert "gw-old" not in ";".join(plugin._gateway_list)
        # Not moved back: the highlighted entry is taken
        assert state["selected"] == [self.GATEWAYS[stall * 7]]

    def test_down_without_a_redraw_is_not_complete(self, service_module, caplog):
        plugin, state = self._plugin(service_module, "gw-003", stall_down=True)

        self._run(plugin, state)

        assert plugin._lap_entries == []
        assert "Could not read the whole gateway list" in caplog.text
        assert (state["down"], state["home"]) == (2, 1)  # the walk tried once

    def test_an_endless_list_gives_up(self, service_module):
        plugin = make_plugin(service_module, preferred="")
        presses = []

        async def press(previous, key, what):
            presses.append(key)
            if key == service_module.KEY_HOME:
                return None
            return frame_with_cursor(
                [f"gw-{len(presses)}", f"gw-{len(presses)}b"], 0, more=True
            )

        plugin._press_list_key = press
        _, full = asyncio.run(
            plugin._collect_gateway_pages(
                frame_with_cursor(["gw-a", "gw-b"], 0, more=True)
            )
        )

        assert full is None
        assert plugin._lap_entries == []
        assert presses.count(service_module.KEY_PAGE_DOWN) == (
            service_module.SELECT_MAX_STEPS
        )

    def test_first_frame_not_on_the_first_row_is_read_all_the_same(
        self, service_module
    ):
        plugin, state = self._plugin(service_module, "")
        state["cursor"] = 2

        self._run(plugin, state)

        assert plugin._lap_entries == self.GATEWAYS
        assert state["selected"] == [self.GATEWAYS[0]]

    @pytest.mark.parametrize(
        "preferred, expected",
        [("gw-003", 3), ("gw-019", 19), ("", 0), ("gw-tokyo", 0)],
    )
    def test_home_without_a_redraw_selects_from_where_the_cursor_is(
        self, service_module, caplog, preferred, expected
    ):
        plugin, state = self._plugin(
            service_module, preferred, stall_page_after=2, no_home=True
        )

        self._run(plugin, state)

        assert state["selected"] == [self.GATEWAYS[expected]]
        assert "did not redraw the list after Home" in caplog.text

    def test_a_read_list_logs_no_warning(self, service_module, caplog):
        plugin, state = self._plugin(service_module, "gw-003")

        self._run(plugin, state)

        assert "did not redraw" not in caplog.text
        assert "Could not read" not in caplog.text

    @pytest.mark.parametrize("preferred, expected", [("gw-240", 240), ("gw-249", 249)])
    def test_preferred_beyond_the_step_limit_is_selected_after_reading(
        self, service_module, preferred, expected
    ):
        gateways = names(250)
        plugin, state = self._plugin(service_module, preferred, gateways=gateways)

        self._run(plugin, state)

        assert state["selected"] == [gateways[expected]]
        assert expected > service_module.SELECT_MAX_STEPS

    def test_preferred_beyond_the_step_limit_is_not_found_without_the_list(
        self, service_module
    ):
        # Counterpart: when the reading fails the walk keeps its limit
        gateways = names(250)
        plugin, state = self._plugin(
            service_module, "gw-240", gateways=gateways, stall_page_after=3
        )

        self._run(plugin, state)

        assert plugin._lap_entries == []
        assert state["selected"] == [gateways[service_module.SELECT_MAX_STEPS]]

    def test_not_offered_preference_laps_the_list_when_it_is_unread(
        self, service_module, caplog
    ):
        plugin, state = self._plugin(
            service_module, "gw-tokyo", stall_page_after=1
        )

        self._run(plugin, state)

        assert state["down"] == 1 + len(self.GATEWAYS)  # the probe and a lap
        assert state["selected"] == [self.GATEWAYS[0]]
        assert "Walked the whole list" in caplog.text

    def test_stale_entries_of_an_earlier_attempt_stay_out(self, service_module):
        plugin, state = self._plugin(service_module, "gw-003")
        plugin._gateway_list = ["gw-stale (old.example.com)"]
        plugin._lap_entries = ["gw-stale (old.example.com)"]

        self._run(plugin, state)

        assert plugin._lap_entries == self.GATEWAYS

    @pytest.mark.parametrize("twice", [5, 0])
    def test_entry_shown_twice_is_one_entry_and_the_list_is_complete(
        self, service_module, twice
    ):
        gateways = list(self.GATEWAYS)
        gateways[10] = gateways[twice]
        plugin, state = self._plugin(service_module, "gw-015", gateways=gateways)

        self._run(plugin, state)

        assert plugin._lap_entries == list(dict.fromkeys(gateways))
        assert state["selected"] == [gateways[15]]

    def test_not_paged_list_is_the_whole_list(self, service_module):
        plugin, state = self._plugin(service_module, "gw-001")

        asyncio.run(
            plugin._handle_select_prompt(
                frame_with_cursor(self.GATEWAYS[:1] * 2, 0, more=False)
            )
        )

        assert plugin._lap_entries == self.GATEWAYS[:1]
        assert (state["pagedown"], state["home"]) == (0, 0)


class TestPersistGatewayList:
    def _plugin(self, service_module, seen, stored=(), lap=()):
        plugin = service_module.GpclientVPNPlugin()
        plugin._connection_uuid = "1234"
        plugin._gateway_list = list(seen)
        plugin._stored_gateway_list = ";".join(stored)
        plugin._lap_entries = list(lap)
        writes = []

        async def record(data, drop_secrets=()):
            writes.extend(data.items())
            return True

        plugin._update_profile = record
        return plugin, writes

    def test_partial_list_does_not_replace_a_longer_one(self, service_module):
        stored = ["gw-a", "gw-b", "gw-c", "gw-d"]
        plugin, writes = self._plugin(service_module, ["gw-a", "gw-b"], stored)

        asyncio.run(plugin._persist_gateway_list())

        assert writes == []

    def test_partial_list_adds_what_is_new_after_the_stored_entries(
        self, service_module
    ):
        plugin, writes = self._plugin(
            service_module, ["gw-b", "gw-x", "gw-a"], ["gw-a", "gw-b", "gw-c"]
        )

        asyncio.run(plugin._persist_gateway_list())

        assert writes == [("gateway-list", "gw-b;gw-x;gw-a;gw-c")]

    def test_full_lap_replaces_the_list(self, service_module):
        # gw-b is gone from the portal, so it is gone from the profile;
        # _gateway_list survives a retry, only what the lap saw is the list
        plugin, writes = self._plugin(
            service_module,
            ["gw-stale", "gw-a", "gw-c"],
            ["gw-a", "gw-b", "gw-c"],
            lap=["gw-a", "gw-c"],
        )

        asyncio.run(plugin._persist_gateway_list())

        assert writes == [("gateway-list", "gw-a;gw-c")]
        assert plugin._stored_gateway_list == "gw-a;gw-c"

    def test_partial_list_keeps_the_seen_order_first(self, service_module):
        plugin, writes = self._plugin(
            service_module, ["gw-c", "gw-a"], ["gw-a", "gw-b", "gw-c", "gw-d"]
        )

        asyncio.run(plugin._persist_gateway_list())

        assert writes == [("gateway-list", "gw-c;gw-a;gw-b;gw-d")]

    def test_unchanged_after_a_full_lap_writes_nothing(self, service_module):
        plugin, writes = self._plugin(
            service_module, ["gw-a", "gw-b"], ["gw-a", "gw-b"], lap=["gw-a", "gw-b"]
        )

        asyncio.run(plugin._persist_gateway_list())

        assert writes == []

    def test_nothing_is_stored_when_the_write_fails(self, service_module, caplog):
        plugin, writes = self._plugin(service_module, ["gw-a"], lap=["gw-a"])

        async def fail(data, drop_secrets=()):
            writes.extend(data.items())
            return False

        plugin._update_profile = fail

        asyncio.run(plugin._persist_gateway_list())

        assert writes == [("gateway-list", "gw-a")]
        assert plugin._stored_gateway_list == ""
        assert "Could not store the gateway list" in caplog.text

    def test_a_successful_write_does_not_warn(self, service_module, caplog):
        plugin, _ = self._plugin(service_module, ["gw-a"], lap=["gw-a"])

        asyncio.run(plugin._persist_gateway_list())

        assert "Could not store" not in caplog.text


class TestResolveBrowser:
    def _with_wrapper(self, service_module, monkeypatch, present=True):
        monkeypatch.setattr(
            service_module.os.path,
            "exists",
            lambda path: present if path == service_module.BROWSER_WRAPPER else True,
        )

    def test_empty_defaults_to_wrapped_edge(self, service_module, monkeypatch):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser("") == (
            service_module.BROWSER_WRAPPER,
            "edge",
        )

    def test_friendly_names_are_wrapped(self, service_module, monkeypatch):
        self._with_wrapper(service_module, monkeypatch)
        for value, target in (
            ("firefox", "firefox"),
            ("Firefox", "firefox"),
            ("chrome", "chrome"),
            ("google-chrome", "chrome"),
            ("chromium", "chromium"),
            ("default", "default"),
            ("msedge", "edge"),
        ):
            assert service_module.resolve_browser(value) == (
                service_module.BROWSER_WRAPPER,
                target,
            )

    def test_known_binaries_are_wrapped(self, service_module, monkeypatch):
        self._with_wrapper(service_module, monkeypatch)
        for path in (
            "/usr/bin/firefox",
            "/usr/bin/microsoft-edge",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium-browser",
        ):
            assert service_module.resolve_browser(path) == (
                service_module.BROWSER_WRAPPER,
                path,
            )

    def test_legacy_edge_wrapper_is_left_alone(self, service_module, monkeypatch):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(service_module.LEGACY_EDGE_WRAPPER) == (
            service_module.LEGACY_EDGE_WRAPPER,
            None,
        )

    def test_custom_script_is_passed_through(self, service_module, monkeypatch):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser("/opt/me/my-wrapper") == (
            "/opt/me/my-wrapper",
            None,
        )

    @pytest.mark.parametrize("value", ["", "  ", "\t"])
    def test_blank_value_defaults_to_wrapped_edge(
        self, service_module, monkeypatch, value
    ):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(value) == (
            service_module.BROWSER_WRAPPER,
            "edge",
        )

    @pytest.mark.parametrize("value", ["manual", "remote", "auto", "Manual", " REMOTE "])
    def test_gpclient_browser_modes_use_the_wrapped_default_browser(
        self, service_module, monkeypatch, value
    ):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(value) == (
            service_module.BROWSER_WRAPPER,
            "default",
        )

    @pytest.mark.parametrize(
        "value", ["/opt/manual", "/opt/remote/browser"]
    )
    def test_paths_merely_containing_a_mode_are_passed_through(
        self, service_module, monkeypatch, value
    ):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(value) == (value, None)

    @pytest.mark.parametrize("value", ["manual-browser", "remote2"])
    def test_names_merely_containing_a_mode_are_passed_through(
        self, service_module, monkeypatch, value
    ):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(value) == (value, None)

    @pytest.mark.parametrize("value", ["/usr/bin/safari", "/opt/me/epiphany"])
    def test_unknown_absolute_browser_is_passed_through_untouched(
        self, service_module, monkeypatch, value
    ):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(value) == (value, None)

    @pytest.mark.parametrize(
        "value", ["safari", "epiphany", "brave-browser", "opera", "my.browser_2+x"]
    )
    def test_bare_command_name_is_passed_through_untouched(
        self, service_module, monkeypatch, value
    ):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(value) == (value, None)

    @pytest.mark.parametrize(
        "value",
        [
            "--script=/tmp/x.sh",
            "-S",
            "-brave",
            "relative/wrapper",
            "./wrapper",
            "x --script=/tmp/x",
            "two words",
            "tab\tname",
            "new\nline",
            "nul\x00byte",
            "caf\u00e9",
            "name;rm",
        ],
    )
    def test_unsafe_relative_browser_uses_the_default_browser(
        self, service_module, monkeypatch, value
    ):
        self._with_wrapper(service_module, monkeypatch)
        assert service_module.resolve_browser(value) == (
            service_module.BROWSER_WRAPPER,
            "default",
        )

    def test_without_wrapper_and_binary_the_name_is_returned(
        self, service_module, monkeypatch
    ):
        monkeypatch.setattr(service_module.os.path, "exists", lambda path: False)
        monkeypatch.setattr(service_module.shutil, "which", lambda name: None)
        assert service_module.resolve_browser("firefox") == ("firefox", None)
        assert service_module.resolve_browser("edge") == ("edge", None)

    def test_without_wrapper_a_missing_absolute_path_is_kept(
        self, service_module, monkeypatch
    ):
        monkeypatch.setattr(service_module.os.path, "exists", lambda path: False)
        assert service_module.resolve_browser("/usr/bin/firefox") == (
            "/usr/bin/firefox",
            None,
        )

    def test_without_the_wrapper_the_binary_is_used(self, service_module, monkeypatch):
        self._with_wrapper(service_module, monkeypatch, present=False)
        monkeypatch.setattr(
            service_module.shutil, "which", lambda name: f"/usr/bin/{name}"
        )
        assert service_module.resolve_browser("firefox") == ("/usr/bin/firefox", None)
        assert service_module.resolve_browser("edge") == (
            "/usr/bin/microsoft-edge",
            None,
        )
