import hashlib
import unittest
import json
import importlib
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from ikabot.function.constructionList import (
    _getFreeSpeedupParams,
    tryFreeBuildingSpeedup,
)

construction = importlib.import_module("ikabot.function.constructionList")


class TestFreeBuildingSpeedup(unittest.IsolatedAsyncioTestCase):
    def _response(self, cost):
        popup = '''<a class="button" id="js_buildingSpeedupActivateBtn"
            href="?action=Premium&amp;function=buildingSpeedup&amp;cityId=14075&amp;position=10&amp;level=3&amp;backgroundView=city&amp;currentCityId=14075&amp;actionRequest=old">
            Activate (<span title="Ambrosia" class="ambrosiaIcon">{}</span>)</a>'''.format(cost)
        return json.dumps([["replaceElement", ["#buildingSpeedup", popup]]])

    def test_rejects_nonzero_ambrosia_cost(self):
        self.assertIsNone(_getFreeSpeedupParams(self._response(4), "14075", 10))

    def test_rejects_various_nonzero_ambrosia_costs(self):
        for cost in (1, 4, 20, 100, 1500):
            with self.subTest(cost=cost):
                self.assertIsNone(
                    _getFreeSpeedupParams(self._response(cost), "14075", 10)
                )

    def test_rejects_nonzero_cost_with_surrounding_whitespace(self):
        response = self._response_with_span(
            '<span title="Ambrosia" class="ambrosiaIcon">\n  20\n</span>'
        )

        self.assertIsNone(_getFreeSpeedupParams(response, "14075", 10))

    def test_rejects_nonzero_cost_with_reordered_span_attributes(self):
        response = self._response_with_span(
            '<span class="ambrosiaIcon" title="Ambrosia">20</span>'
        )

        self.assertIsNone(_getFreeSpeedupParams(response, "14075", 10))

    def test_rejects_nonzero_cost_in_raw_popup(self):
        popup = json.loads(self._response(20))[0][1][1]

        self.assertIsNone(_getFreeSpeedupParams(popup, "14075", 10))

    def test_rejects_nonzero_cost_with_non_numeric_text(self):
        response = self._response_with_span(
            '<span title="Ambrosia" class="ambrosiaIcon">20 Ambrosia</span>'
        )

        self.assertIsNone(_getFreeSpeedupParams(response, "14075", 10))

    def test_rejects_zero_outer_span_hiding_nonzero_inner_cost(self):
        response = self._response_with_span(
            '<span class="ambrosiaIcon">0<span class="ambrosiaIcon">20</span></span>'
        )

        self.assertIsNone(_getFreeSpeedupParams(response, "14075", 10))

    def test_rejects_duplicate_spans_with_mixed_zero_and_nonzero_costs(self):
        for spans in (
            '<span class="ambrosiaIcon">0</span> <span class="ambrosiaIcon">20</span>',
            '<span class="ambrosiaIcon">20</span> <span class="ambrosiaIcon">0</span>',
        ):
            with self.subTest(spans=spans):
                response = self._response_with_span(spans)

                self.assertIsNone(_getFreeSpeedupParams(response, "14075", 10))

    def test_builds_guarded_zero_cost_request(self):
        params = _getFreeSpeedupParams(self._response(0), "14075", 10)

        self.assertEqual(params["action"], "Premium")
        self.assertEqual(params["function"], "buildingSpeedup")
        self.assertEqual(params["level"], "3")

    def test_rejects_zero_cost_request_for_another_position(self):
        self.assertIsNone(_getFreeSpeedupParams(self._response(0), "14075", 11))

    def _response_with_span(self, span):
        response = json.loads(self._response(0))
        response[0][1][1] = response[0][1][1].replace(
            '<span title="Ambrosia" class="ambrosiaIcon">0</span>', span
        )
        return json.dumps(response)

    def test_rejects_nested_ambrosia_spans_hiding_nonzero_cost(self):
        response = self._response_with_span(
            '<span class="ambrosiaIcon">20<span class="ambrosiaIcon">0</span></span>'
        )

        self.assertIsNone(_getFreeSpeedupParams(response, "14075", 10))

    def test_rejects_duplicate_ambrosia_spans_in_one_button(self):
        response = self._response_with_span(
            '<span class="ambrosiaIcon">0</span> <span class="ambrosiaIcon">0</span>'
        )

        self.assertIsNone(_getFreeSpeedupParams(response, "14075", 10))

    def test_accepts_raw_popup_with_reordered_span_attributes(self):
        response = self._response(0)
        popup = json.loads(response)[0][1][1].replace(
            'title="Ambrosia" class="ambrosiaIcon"',
            'class="ambrosiaIcon" title="Ambrosia"',
        )

        self.assertIsNotNone(_getFreeSpeedupParams(popup, "14075", 10))

    def test_ignores_earlier_button_reference_in_ajax_response(self):
        response = json.loads(self._response(0))
        response.insert(0, ["update", ["#js_buildingSpeedupActivateBtn"]])

        self.assertIsNotNone(
            _getFreeSpeedupParams(json.dumps(response), "14075", 10)
        )

    def test_allows_popup_to_omit_replaceable_request_metadata(self):
        response = self._response(0).replace(
            "&amp;backgroundView=city&amp;currentCityId=14075&amp;actionRequest=old",
            "",
        )

        self.assertIsNotNone(_getFreeSpeedupParams(response, "14075", 10))

    async def test_never_posts_premium_request_for_nonzero_cost(self):
        session = Mock()
        session.post = AsyncMock(return_value=self._response(4))

        self.assertFalse(await tryFreeBuildingSpeedup(session, "14075", {"position": 10}))
        self.assertEqual(session.post.call_count, 1)

    async def test_never_posts_premium_request_for_any_nonzero_cost(self):
        for cost in (1, 20, 1500):
            with self.subTest(cost=cost):
                session = Mock()
                session.post = AsyncMock(return_value=self._response(cost))

                self.assertFalse(
                    await tryFreeBuildingSpeedup(session, "14075", {"position": 10})
                )
                self.assertEqual(session.post.call_count, 1)

    async def test_never_posts_premium_request_for_nested_nonzero_cost(self):
        session = Mock()
        session.post = AsyncMock(return_value=self._response_with_span(
            '<span class="ambrosiaIcon">20<span class="ambrosiaIcon">0</span></span>'
        ))

        self.assertFalse(await tryFreeBuildingSpeedup(session, "14075", {"position": 10}))
        self.assertEqual(session.post.call_count, 1)

    async def test_posts_premium_request_for_zero_cost(self):
        session = Mock()
        session.post = AsyncMock(side_effect=[self._response(0), self._response(0), "ok"])

        with patch.object(construction, "wait", new_callable=AsyncMock):
            self.assertTrue(await tryFreeBuildingSpeedup(session, "14075", {"position": 10}))
        self.assertEqual(session.post.call_count, 3)
        requests = [request.kwargs["params"] for request in session.post.call_args_list]
        self.assertEqual(requests[0]["view"], "buildingSpeedup")
        self.assertEqual(requests[1]["view"], "buildingSpeedup")
        self.assertEqual(requests[2]["action"], "Premium")

    async def test_rechecks_cost_after_random_wait(self):
        session = Mock()
        current_cost = [0]
        session.post = AsyncMock(side_effect=lambda **_: self._response(current_cost[0]))

        async def change_cost_during_wait(*_):
            self.assertEqual(session.post.call_count, 1)
            current_cost[0] = 20

        with patch.object(construction, "wait", new_callable=AsyncMock, side_effect=change_cost_during_wait) as mocked_wait:
            self.assertFalse(await tryFreeBuildingSpeedup(session, "14075", {"position": 10}))

        mocked_wait.assert_called_once()
        self.assertEqual(session.post.call_count, 2)
        for request in session.post.call_args_list:
            self.assertEqual(request.kwargs["params"].get("view"), "buildingSpeedup")

    async def test_rejects_invalid_popup_after_random_wait(self):
        for response in (
            "invalid response",
            self._response_with_span(""),
            self._response(0).replace("cityId=14075", "cityId=99999"),
            self._response(0).replace("position=10", "position=11"),
        ):
            with self.subTest(response=response):
                session = Mock()
                session.post = AsyncMock(side_effect=[self._response(0), response])

                with patch.object(construction, "wait", new_callable=AsyncMock):
                    self.assertFalse(await tryFreeBuildingSpeedup(session, "14075", {"position": 10}))

                self.assertEqual(session.post.call_count, 2)
                for request in session.post.call_args_list:
                    self.assertEqual(request.kwargs["params"].get("view"), "buildingSpeedup")


class TestConstructionSpeedupOptIn(unittest.IsolatedAsyncioTestCase):
    def test_expected_time_takes_the_free_speedup_off_each_level(self):
        for enabled, random_wait, seconds, expected in (
            (False, 30, 3600, 3600),
            (True, 30, 3600, 3320),
            (True, 30, 300, 20),
            # it ends by itself before the speedup
            (True, 30, 10, 10),
            (True, 2000, 3600, 3600),
            # nothing left, or a time the game did not show
            (True, 30, -50, 0),
            (True, 30, None, 0),
        ):
            with (
                self.subTest(enabled=enabled, random_wait=random_wait, seconds=seconds),
                patch.object(construction, "CONSTRUCTION_FREE_SPEEDUP", enabled),
                patch.object(construction, "SPEEDUP_RANDOMWAIT", random_wait),
            ):
                self.assertEqual(construction.expected_time(seconds), expected)

    async def test_wait_and_total_follow_the_speedup_opt_in(self):
        # the first status, and the last one: the full time if the game does not offer the speedup
        for enabled, remaining, speedup_result, expected_calls, expected_wait, first, last in (
            (False, 600, True, 0, 610, (600, 1200), (600, 1200)),
            (False, 300, True, 0, 310, (300, 900), (300, 900)),
            (False, 200, True, 0, 210, (200, 800), (200, 800)),
            (True, 600, True, 0, 300, (320, 640), (320, 640)),
            (True, 301, True, 0, 5, (21, 341), (21, 341)),
            (True, 300, True, 1, 5, (20, 340), (5, 325)),
            (True, 200, True, 1, 5, (20, 340), (5, 325)),
            (True, 200, False, 1, 5, (20, 340), (200, 520)),
            (True, 0, True, 0, 5, (0, 320), (0, 320)),
        ):
            with self.subTest(enabled=enabled, remaining=remaining, speedup_result=speedup_result):
                session = Mock()
                session.get = AsyncMock(return_value="")
                building = {"name": "Town hall", "level": 2, "completed": 1000 + remaining}
                active = {"cityName": "Athens", "position": [building]}
                finished = {"cityName": "Athens", "position": []}
                with (
                    patch.object(construction, "CONSTRUCTION_FREE_SPEEDUP", enabled),
                    patch.object(construction, "SPEEDUP_RANDOMWAIT", 30),
                    patch.object(construction, "_formatEndTime", side_effect=lambda end: str(int(end) - 1000)),
                    patch.object(construction.time, "time", return_value=1000),
                    patch.object(construction, "getCity", side_effect=[active, finished, finished]),
                    patch.object(construction, "tryFreeBuildingSpeedup", new_callable=AsyncMock, return_value=speedup_result) as speedup,
                    patch.object(construction, "sendToBotDebug", new_callable=AsyncMock),
                    patch.object(construction, "wait", new_callable=AsyncMock) as wait,
                ):
                    result = await construction.waitForConstruction(session, "14075", 3, [600])

                self.assertIs(result, finished)
                self.assertEqual(speedup.call_count, expected_calls)
                wait.assert_called_once_with(expected_wait)
                statuses = [call.args[0] + "," for call in session.setStatus.call_args_list]
                self.assertIn(", ends {}, all done {},".format(*first), statuses[0])
                self.assertIn(", ends {}, all done {},".format(*last), statuses[-1])
                if not enabled:
                    self.assertFalse(any(
                        "speedup" in call.args[0]
                        for call in session.setStatus.call_args_list
                    ))


class TestConstructionTimeUnits(unittest.IsolatedAsyncioTestCase):
    def test_months_and_years_are_not_read_as_minutes(self):
        day = 86400
        for text, seconds in (
            ("25m 34s", 25 * 60 + 34),
            ("1M 7D", 37 * day),
            ("1A 3M", 455 * day),
        ):
            with self.subTest(text=text):
                row = '<td class="costs"><div>1</div></td><td class="costs">{}</td>'.format(text)
                self.assertEqual(construction._parseConstructionTime(row), seconds)

    async def _read(self, page, text):
        construction._time_units.clear()
        self.addCleanup(construction._time_units.clear)
        session = Mock()
        session.get = AsyncMock(return_value=page)
        row = '<td class="costs"><div>1</div></td><td class="costs">{}</td>'.format(text)
        return construction._parseConstructionTime(row, await construction.getTimeUnits(session))

    async def test_units_are_the_ones_of_the_game_page(self):
        day = 86400
        # the French labels are the ones of a French server, the others are samples of other alphabets,
        # of letters which mean something else elsewhere (Turkish "d" is a minute) and of longer labels
        for labels, text, seconds in (
            (("A", "M", "j", "h", "m", "s"), "4j 2h", 4 * day + 2 * 3600),
            (("J", "M", "T", "h", "m", "s"), "1T 5h", day + 5 * 3600),
            (("A", "M", "G", "o", "m", "s"), "2G 3o", 2 * day + 3 * 3600),
            (("\u0413", "M", "\u0434", "\u0447", "\u043c", "\u0441"), "3\u0434 4\u0447", 3 * day + 4 * 3600),
            (("R", "M", "d", "g", "m", "s"), "1d 7g", day + 7 * 3600),
            (("Y", "A", "G", "s", "d", "sn"), "5s 12d", 5 * 3600 + 12 * 60),
            (("Y", "A", "G", "sa", "d", "s"), "5sa 9s", 5 * 3600 + 9),
        ):
            with self.subTest(text=text):
                names = ("year", "month", "day", "hour", "minute", "second")
                page = '..."timeunits":{"short":%s},"language":"xx"...' % json.dumps(dict(zip(names, labels)))
                self.assertEqual(await self._read(page, text), seconds)

    async def test_each_server_language_has_its_own_units(self):
        # the menu serves the command line for several accounts, which may play in different languages
        construction._time_units.clear()
        self.addCleanup(construction._time_units.clear)
        for server, day in (("fr", "j"), ("de", "T")):
            session = Mock(servidor=server)
            names = {"year": "Y", "month": "M", "day": day, "hour": "h", "minute": "m", "second": "s"}
            session.get = AsyncMock(return_value='"timeunits":{"short":%s}' % json.dumps(names))
            self.assertEqual((await construction.getTimeUnits(session))[day], 86400)

    async def test_unreadable_page_keeps_the_usual_letters(self):
        self.assertEqual(await self._read("<html></html>", "1j 9h"), 86400 + 9 * 3600)
        self.assertEqual(await self._read("<html></html>", "1D 9h"), 86400 + 9 * 3600)


class TestConstructionAsyncHelpers(unittest.IsolatedAsyncioTestCase):
    async def test_checkhash_uses_httpx_and_caches(self):
        construction._hash_cache.clear()
        self.addCleanup(construction._hash_cache.clear)
        payload = b"wood-icon-bytes"
        wood_digest = hashlib.md5(payload).hexdigest()

        async def fake_aiter_bytes(_size):
            yield payload

        fake_resp = MagicMock()
        fake_resp.aiter_bytes = fake_aiter_bytes
        stream_cm = AsyncMock()
        stream_cm.__aenter__.return_value = fake_resp
        client = MagicMock()
        client.stream.return_value = stream_cm
        client_cm = AsyncMock()
        client_cm.__aenter__.return_value = client

        with (
            patch.object(construction.config, "material_img_hash", [wood_digest, "a", "b", "c", "d"]),
            patch.object(construction.httpx, "AsyncClient", return_value=client_cm) as mock_client,
        ):
            self.assertEqual(await construction.checkhash("https://cdn.example/wood.png"), "wood")
            self.assertEqual(await construction.checkhash("https://cdn.example/wood.png"), "wood")
            self.assertEqual(mock_client.call_count, 1)
            self.assertIs(mock_client.call_args.kwargs.get("follow_redirects"), True)

    async def test_checkhash_raises_value_error_on_unmatched_hash(self):
        construction._hash_cache.clear()
        self.addCleanup(construction._hash_cache.clear)

        async def fake_aiter_bytes(_size):
            yield b"unknown-bytes"

        fake_resp = MagicMock()
        fake_resp.aiter_bytes = fake_aiter_bytes
        stream_cm = AsyncMock()
        stream_cm.__aenter__.return_value = fake_resp
        client = MagicMock()
        client.stream.return_value = stream_cm
        client_cm = AsyncMock()
        client_cm.__aenter__.return_value = client

        with (
            patch.object(construction.config, "material_img_hash", ["0", "1", "2", "3", "4"]),
            patch.object(construction.httpx, "AsyncClient", return_value=client_cm),
        ):
            with self.assertRaisesRegex(ValueError, "Unknown material image hash"):
                await construction.checkhash("https://cdn.example/unknown.png")

    async def test_configurator_filters_empty_origin_lists_for_prepare(self):
        city = {
            "id": "100",
            "name": "Capital",
            "x": "10",
            "y": "20",
            "endUpgradeTime": 0,
            "availableResources": [0, 0, 0, 0, 0],
            "position": [
                {"position": 0, "building": "townHall", "name": "Town Hall", "level": 1, "isBusy": False, "isMaxLevel": False, "canUpgrade": True},
            ],
        }
        target = {
            "position": 0, "building": "townHall", "name": "Town Hall",
            "new": False, "level": 1, "upgradeTo": 2, "item": 0, "transport": None,
        }
        plan_result = {
            "targets": [{"upgradeTo": 2, "requested": 2, "costs": [100, 0, 50, 0, 0], "missing": [100, 0, 50, 0, 0], "times": [60]}],
            "steps": [{"time": 60}],
        }
        own = (["100", "101"], {"100": {"name": "Capital", "tradegood": 2}, "101": {"name": "WoodCity", "tradegood": 0}})
        wood_city = {"id": "101", "name": "WoodCity", "availableResources": [500, 0, 500, 0, 0]}
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")

        captured = {}

        async def fake_transport_form(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            captured["info_fn"] = kwargs.get("info_fn")
            return {
                "action": "transport",
                "use_freighters": False,
                "use_rounding": True,
                "providers_0": ["101"],
                "providers_2": [],
                "expand_if_short": True,
            }

        # Partial empty origins: wood has provider 101, marble is empty []
        with (
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "tui_active", return_value=False),
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(target)])),
            patch.object(construction, "tui_confirm", new_callable=AsyncMock, return_value=False),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=plan_result),
            patch.object(construction, "getCity", return_value=wood_city),
            patch.object(construction, "tui_form", new_callable=AsyncMock, side_effect=fake_transport_form),
            patch.object(construction, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await construction.constructionList(session, None, None, [])

        # Dynamic transport form checks: persistent breadcrumb + conditional shortfall toggle
        info_txt = captured["info_fn"](
            {"action": "transport", "providers_0": ["101"], "providers_2": []}
        )
        self.assertIn("City: Capital [10:20]", info_txt)
        self.assertIn("Town Hall", info_txt)
        fields = captured["fields"]
        self.assertTrue(
            fields["expand_if_short"].visible_when(
                {"action": "transport", "providers_0": ["101"], "providers_2": []}
            )
        )
        self.assertFalse(
            fields["expand_if_short"].visible_when(
                {"action": "transport", "providers_0": ["101"], "providers_2": ["101"]}
            )
        )

        self.assertEqual(cfg["buildings"][0]["transport"]["origins"], {"wood": ["101"]})
        self.assertNotIn("marble", cfg["buildings"][0]["transport"]["origins"])

        # Round-trip through prepare_constructionList succeeds!
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        with (
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "getCityById", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=plan_result),
        ):
            prepared = await construction.prepare_constructionList(session, **clean_cfg)
        self.assertEqual(prepared["buildings"][0]["transport"]["origins"], {"wood": ["101"]})

        # All-empty origins with expand_if_short=True: transport key must be omitted completely
        with (
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "tui_active", return_value=False),
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(target)])),
            patch.object(construction, "tui_confirm", new_callable=AsyncMock, return_value=False),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=plan_result),
            patch.object(construction, "getCity", return_value=wood_city),
            patch.object(
                construction,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "action": "transport",
                    "use_freighters": False,
                    "use_rounding": True,
                    "providers_0": [],
                    "providers_2": [],
                    "expand_if_short": True,
                },
            ),
            patch.object(construction, "tui_message", new_callable=AsyncMock),
        ):
            cfg2 = await construction.constructionList(session, None, None, [])
        self.assertNotIn("transport", cfg2["buildings"][0])
        self.assertIs(cfg2["expand"], True)

    async def test_session_expired_reraises_without_sending_bot_alert(self):
        from ikabot.web.session import SessionExpiredError

        session = MagicMock()
        session.get = AsyncMock(side_effect=SessionExpiredError("expired"))
        with patch.object(construction, "sendToBot", new_callable=AsyncMock) as mock_bot:
            with self.assertRaises(SessionExpiredError):
                await construction.sendResourcesNeeded(
                    session, "100", [100, 0, 0, 0, 0], {0: [{"id": "101"}]}
                )
            with self.assertRaises(SessionExpiredError):
                await construction.do_it(
                    session,
                    city_id="100",
                    buildings=[{"position": 0, "building": "townHall", "upgradeTo": 2}],
                )
        mock_bot.assert_not_awaited()

    async def test_research_cost_factor_supports_sync_and_async_session_data(self):
        studies = {
            "currResearchType": {
                "a": {"liClass": "explored", "aHref": "?researchId=2020"},
                "b": {"liClass": "explored", "aHref": "?researchId=2060"},
                "c": {"liClass": "explored", "aHref": "?researchId=2100"},
            }
        }
        resp = json.dumps([None, None, [None, {"new_js_params": json.dumps(studies)}]])

        # AsyncProxySession style (awaitable getSessionData / setSessionData)
        async_session = Mock()
        async_session.getSessionData = AsyncMock(return_value={})
        async_session.setSessionData = AsyncMock()
        async_session.post = AsyncMock(return_value=resp)
        self.assertAlmostEqual(await construction.research_cost_factor(async_session, {"id": "111"}), 0.86)
        async_session.setSessionData.assert_awaited_once_with({"reduccion_inv_max": True})

        # AsyncSession style (sync getSessionData / setSessionData)
        sync_session = Mock()
        sync_session.getSessionData = Mock(return_value={"reduccion_inv_max": True})
        self.assertAlmostEqual(await construction.research_cost_factor(sync_session, {"id": "111"}), 0.86)


class TestConstructionTuiConfigurator(unittest.IsolatedAsyncioTestCase):
    def _sample_city(self):
        return {
            "id": "100",
            "name": "Capital",
            "x": "10",
            "y": "20",
            "endUpgradeTime": 0,
            "availableResources": [5000, 0, 5000, 0, 0],
            "position": [
                {"position": 0, "building": "townHall", "name": "Town Hall", "level": 5, "isBusy": False, "isMaxLevel": False, "canUpgrade": True},
                {"position": 1, "building": "empty", "name": "empty", "type": "land", "isBusy": False},
            ],
        }

    def _sample_own_two(self):
        return (
            ["100", "200"],
            {
                "100": {"id": "100", "name": "Capital", "tradegood": "1", "coords": "[10:20]"},
                "200": {"id": "200", "name": "Sparta", "tradegood": "2", "coords": "[11:21]"},
            },
        )

    def _sample_city_two(self):
        return {
            "id": "200",
            "name": "Sparta",
            "x": "11",
            "y": "21",
            "endUpgradeTime": 0,
            "availableResources": [5000, 0, 5000, 0, 0],
            "position": [
                {"position": 0, "building": "townHall", "name": "Town Hall", "level": 3, "isBusy": True, "isMaxLevel": False, "canUpgrade": True},
                {"position": 1, "building": "academy", "name": "Academy", "level": 2, "isBusy": False, "isMaxLevel": False, "canUpgrade": False},
            ],
        }

    async def test_cancel_inside_choose_places_returns_none(self):
        city = self._sample_city()
        own = (["100"], {"100": {"name": "Capital", "tradegood": "1"}})
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        captured = {}

        async def fake_form(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            captured["info_fn"] = kwargs.get("info_fn")
            return None

        with (
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "tui_active", return_value=False),
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "getCity", return_value=city),
            patch.object(construction, "tui_form", new_callable=AsyncMock, side_effect=fake_form),
        ):
            self.assertIsNone(await construction.constructionList(session, None, None, []))

        fields = captured["fields"]
        self.assertTrue(fields["position"].visible_when({"action": "upgrade"}))
        self.assertFalse(fields["position"].visible_when({"action": "new"}))
        self.assertTrue(fields["empty_plot"].visible_when({"action": "new"}))
        self.assertFalse(fields["empty_plot"].visible_when({"action": "upgrade"}))
        bc = captured["info_fn"]({"action": "upgrade", "position": 0, "target_level": 7})
        self.assertIn("City: Capital [10:20]", bc)
        self.assertIn("Town Hall", bc)
        self.assertIn("Queued: 0 building(s)", bc)

    async def test_cancel_at_order_or_transport_form_returns_none(self):
        city = self._sample_city()
        own = (["100", "101"], {"100": {"name": "Capital", "tradegood": 2}, "101": {"name": "WoodCity", "tradegood": 1}})
        targets = [
            {"position": 0, "building": "townHall", "name": "Town Hall", "new": False, "level": 5, "upgradeTo": 6, "item": 0, "transport": None},
            {"position": 1, "building": "warehouse", "name": "Warehouse", "new": True, "level": 0, "upgradeTo": 2, "item": 1, "transport": None},
        ]
        session = MagicMock()

        # Non-TTY cancel at order select returns None
        with (
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "tui_active", return_value=False),
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(t) for t in targets])),
            patch.object(construction, "tui_select", new_callable=AsyncMock, return_value=None) as mock_order,
        ):
            self.assertIsNone(await construction.constructionList(session, None, None, []))
        mock_order.assert_awaited_once()

        # Cancel on missing-resource transport tui_form returns None cleanly
        missing_plan = {
            "targets": [{"upgradeTo": 6, "requested": 6, "costs": [9000, 0, 0, 0, 0], "missing": [4000, 0, 0, 0, 0], "times": [60]}],
            "steps": [{"time": 60}],
        }
        wood_city = {"id": "101", "name": "WoodCity", "availableResources": [9000, 0, 0, 0, 0]}
        session.get = AsyncMock(return_value="<html></html>")
        with (
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "tui_active", return_value=False),
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(targets[0])])),
            patch.object(construction, "tui_confirm", new_callable=AsyncMock, return_value=False),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=missing_plan),
            patch.object(construction, "getCity", return_value=wood_city),
            patch.object(construction, "tui_form", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await construction.constructionList(session, None, None, []))

    async def test_sufficient_resources_skips_redundant_confirm_and_round_trips(self):
        city = self._sample_city()
        own = (["100"], {"100": {"name": "Capital", "tradegood": "1"}})
        offer = {"building": "warehouse", "name": "Warehouse", "buildingId": "7", "type": "land", "costs": [160, 0, 0, 0, 0], "canAfford": True}
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")

        def fake_plan(_s, _c, tlist, _order="priority", *_args):
            t_summaries = []
            steps = []
            for t in tlist:
                t_summaries.append({
                    "requested": t["upgradeTo"],
                    "upgradeTo": t["upgradeTo"],
                    "costs": [100, 0, 0, 0, 0],
                    "missing": [0, 0, 0, 0, 0],
                    "times": [60],
                })
                steps.append({"time": 60})
            return {"targets": t_summaries, "steps": steps}

        form_seq = [
            {"action": "upgrade", "position": 0, "target_level": 7, "add_more": True},
            {"action": "new", "empty_plot": 1},
            {"building": "7", "target_level": 2},
        ]

        with (
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "tui_active", return_value=False),
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "getCity", return_value=city),
            patch.object(construction, "ground_options", new_callable=AsyncMock, return_value=([offer], "REQ")),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, side_effect=fake_plan),
            patch.object(construction, "tui_form", new_callable=AsyncMock, side_effect=form_seq),
            patch.object(construction, "tui_select", new_callable=AsyncMock, return_value="time"),
            patch.object(construction, "tui_confirm", new_callable=AsyncMock) as mock_confirm,
            patch.object(construction, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await construction.constructionList(session, None, None, [])

        self.assertEqual(cfg["city_id"], "100")
        self.assertEqual(cfg["order"], "time")
        self.assertIs(cfg["expand"], True)
        self.assertIsNone(cfg["transport"])
        self.assertEqual(
            cfg["buildings"],
            [
                {"position": 0, "building": "townHall", "upgradeTo": 7},
                {"position": 1, "building": "warehouse", "upgradeTo": 2},
            ],
        )
        # Sufficient resources skips redundant "Proceed?" confirmations!
        mock_confirm.assert_not_awaited()
        mock_msg.assert_awaited_once()

        # Round-trip through prepare_constructionList
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        with (
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "getCityById", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "buildable_buildings", new_callable=AsyncMock, return_value=([offer], "REQ")),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, side_effect=fake_plan),
        ):
            prepared = await construction.prepare_constructionList(session, **clean_cfg)
        self.assertEqual(prepared, clean_cfg)

    async def test_unified_planner_multi_city_empty_plot_order_and_persistence(self):
        import asyncio
        import io
        import prompt_toolkit.application as pt_app_mod
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output.vt100 import Vt100_Output
        from ikabot.helpers.tui import tui_construction_planner

        city1 = self._sample_city()
        city2 = self._sample_city_two()
        offer_wh = {"building": "warehouse", "name": "Warehouse", "buildingId": "7", "type": "land", "costs": [160, 0, 0, 0, 0], "canAfford": True}
        offer_br = {"building": "barracks", "name": "Barracks", "buildingId": "6", "type": "land", "costs": [200, 0, 0, 0, 0], "canAfford": False}
        city_map = {"100": city1, "200": city2}

        async def _load_city(cid):
            await asyncio.sleep(0.01)
            return city_map[cid]

        async def _load_ground(_city, _pos):
            await asyncio.sleep(0.01)
            return [offer_wh, offer_br]

        for rows, cols in ((24, 80), (15, 60)):
            buf = io.StringIO()
            vt = Vt100_Output(buf, get_size=lambda: Size(rows=rows, columns=cols))
            last_screen = [None]
            real_app = pt_app_mod.Application

            def _spy_app(*args, **kwargs):
                app = real_app(*args, **kwargs)
                app.after_render += lambda a: last_screen.__setitem__(0, a.renderer.last_rendered_screen)
                return app

            def _screen_text():
                scr = last_screen[0]
                if scr is None:
                    return ""
                return "\n".join(
                    "".join(scr.data_buffer[y][x].char for x in range(cols)).rstrip()
                    for y in range(rows)
                )

            async def _wait_text(needle, timeout=2.0):
                loop = asyncio.get_running_loop()
                deadline = loop.time() + timeout
                while loop.time() < deadline:
                    if needle in _screen_text():
                        return True
                    await asyncio.sleep(0.015)
                return needle in _screen_text()

            async def _wait_gone(needle, timeout=1.5):
                loop = asyncio.get_running_loop()
                deadline = loop.time() + timeout
                while loop.time() < deadline:
                    if needle not in _screen_text():
                        return True
                    await asyncio.sleep(0.015)
                return needle not in _screen_text()

            with create_pipe_input() as pipe:
                async def _drive():
                    try:
                        # 1. Wait for initial render, queue pos 0 (Town Hall lv 5 -> 6)
                        self.assertTrue(await _wait_text("Town Hall"))
                        pipe.send_text("\r\r")
                        self.assertTrue(await _wait_text("=> lv 6"))

                        # 2. Down to empty pos 1, open new-building editor (async fetch)
                        pipe.send_text("\x1b[B\r")
                        self.assertTrue(await _wait_text("New building (pos 1)"))
                        # Right -> Barracks, Down -> target level, replace "1" with "2", Enter to save
                        pipe.send_text("\x1b[C\x1b[B\x7f2\r")
                        self.assertTrue(await _wait_text("Build order (Capital)"))

                        # 3. Down to Build order row, Right -> "Shortest construction time first"
                        pipe.send_text("\x1b[B\x1b[C")
                        self.assertTrue(await _wait_text("Shortest construction time first"))

                        # 4. Up to list, Right -> switch city to Sparta (async fetch)
                        pipe.send_text("\x1b[A\x1b[C")
                        self.assertTrue(await _wait_text("Academy"))

                        # 5. Open pos 0 editor (busy lv 3+ => cur 4), Esc cancels edit, re-open and confirm 4 -> 5
                        pipe.send_text("\r")
                        self.assertTrue(await _wait_text("cur 4"))
                        pipe.send_text("\x1b")
                        self.assertTrue(await _wait_gone("cur 4"))
                        pipe.send_text("\r")
                        self.assertTrue(await _wait_text("cur 4"))
                        pipe.send_text("\r")
                        self.assertTrue(await _wait_text("=> lv 5"))

                        # 6. Tab -> Confirm, Enter confirms both cities!
                        pipe.send_text("\t\r")
                    except Exception:
                        pipe.send_text("\x1b\x1b")
                        raise

                driver = asyncio.create_task(_drive())
                with patch.object(pt_app_mod, "Application", side_effect=_spy_app):
                    result = await asyncio.wait_for(
                        tui_construction_planner(
                            [("100", "Capital [10:20]"), ("200", "Sparta [11:21]")],
                            load_city=_load_city,
                            load_ground_options=_load_ground,
                            input=pipe,
                            output=vt,
                        ),
                        timeout=5.0,
                    )
                await driver

            self.assertIsNotNone(result)
            ordered_cids, queued_by_city, order_by_city, cache = result
            self.assertEqual(ordered_cids, ["100", "200"])
            self.assertEqual(order_by_city["100"], "time")
            self.assertEqual(queued_by_city["100"][0]["upgradeTo"], 6)
            self.assertTrue(queued_by_city["100"][1]["new"])
            self.assertEqual(queued_by_city["100"][1]["building"], "barracks")
            self.assertEqual(queued_by_city["100"][1]["upgradeTo"], 2)
            self.assertEqual(queued_by_city["200"][0]["level"], 4)
            self.assertEqual(queued_by_city["200"][0]["upgradeTo"], 5)
            self.assertIn("100", cache)
            self.assertIn("200", cache)

    async def test_construction_list_returns_list_for_multi_city_and_round_trips(self):
        city1 = self._sample_city()
        city2 = self._sample_city_two()
        own = self._sample_own_two()
        session = MagicMock()

        def fake_plan(_s, _c, tlist, _order="priority", *_args):
            return {
                "targets": [
                    {
                        "requested": t["upgradeTo"],
                        "upgradeTo": t["upgradeTo"],
                        "costs": [100, 0, 0, 0, 0],
                        "missing": [0, 0, 0, 0, 0],
                        "times": [60],
                    }
                    for t in tlist
                ],
                "steps": [{"time": 60} for _ in tlist],
            }

        planner_result = (
            ["100", "200"],
            {
                "100": {
                    0: {"position": 0, "building": "townHall", "name": "Town Hall", "new": False, "level": 5, "upgradeTo": 6, "transport": None}
                },
                "200": {
                    0: {"position": 0, "building": "townHall", "name": "Town Hall", "new": False, "level": 4, "upgradeTo": 5, "transport": None}
                },
            },
            {"100": "priority", "200": "cost"},
            {"100": city1, "200": city2},
        )

        with (
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "tui_active", return_value=True),
            patch.object(construction, "tui_construction_planner", new_callable=AsyncMock, return_value=planner_result),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, side_effect=fake_plan),
            patch.object(construction, "tui_confirm", new_callable=AsyncMock) as mock_confirm,
            patch.object(construction, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            configs = await construction.constructionList(session, None, None, [])

        self.assertIsInstance(configs, list)
        self.assertEqual(len(configs), 2)
        self.assertEqual(configs[0]["city_id"], "100")
        self.assertEqual(configs[1]["city_id"], "200")
        self.assertEqual(configs[1]["order"], "cost")
        mock_confirm.assert_not_awaited()
        mock_msg.assert_awaited_once()

        # Both returned configs round-trip through prepare_constructionList
        for cfg, cobj in zip(configs, (city1, city2)):
            clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
            with (
                patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=own),
                patch.object(construction, "getCityById", new_callable=AsyncMock, return_value=cobj),
                patch.object(construction, "plan_steps", new_callable=AsyncMock, side_effect=fake_plan),
            ):
                prepared = await construction.prepare_constructionList(session, **clean_cfg)
            self.assertEqual(prepared, clean_cfg)

    async def test_unified_planner_cancel_returns_none(self):
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        from ikabot.helpers.tui import tui_construction_planner

        city1 = self._sample_city()

        async def _load_city(_cid):
            return city1

        async def _load_ground(_city, _pos):
            return []

        with create_pipe_input() as pipe:
            pipe.send_text("\x1b")
            res = await tui_construction_planner(
                [("100", "Capital [10:20]")],
                load_city=_load_city,
                load_ground_options=_load_ground,
                input=pipe,
                output=DummyOutput(),
            )
        self.assertIsNone(res)

    async def test_choose_places_interactive_tty_default_plus_one(self):
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        from ikabot.helpers.tui import tui_form as real_tui_form

        city = self._sample_city()
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        with create_pipe_input() as pipe:
            # Default: action="upgrade", position=0 (Town Hall lv 5), target_level="" (+1), add_more=False
            # Ctrl+S submits immediately in ONE screen!
            pipe.send_text("\x13")

            async def tty_form(*args, **kwargs):
                return await real_tui_form(*args, input=pipe, output=DummyOutput(), **kwargs)

            with (
                patch.object(construction, "getCity", return_value=city),
                patch.object(construction, "tui_form", side_effect=tty_form),
            ):
                _c, targets = await construction.choose_places(session, "100")

        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["position"], 0)
        self.assertEqual(targets[0]["upgradeTo"], 6)
