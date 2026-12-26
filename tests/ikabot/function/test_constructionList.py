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
    async def test_wait_and_total_follow_real_duration_and_speedup_opt_in(self):
        for enabled, remaining, speedup_result, expected_calls, expected_wait, total in (
            (False, 600, True, 0, 610, 1200),
            (False, 300, True, 0, 310, 900),
            (False, 200, True, 0, 210, 800),
            (True, 600, True, 0, 300, 1200),
            (True, 301, True, 0, 5, 901),
            (True, 300, True, 1, 5, 900),
            (True, 200, True, 1, 5, 800),
            (True, 200, False, 1, 5, 800),
            (True, 0, True, 0, 5, 600),
        ):
            with self.subTest(enabled=enabled, remaining=remaining, speedup_result=speedup_result):
                session = Mock()
                session.get = AsyncMock(return_value="")
                building = {"name": "Town hall", "level": 2, "completed": 1000 + remaining}
                active = {"cityName": "Athens", "position": [building]}
                finished = {"cityName": "Athens", "position": []}
                with (
                    patch.object(construction, "CONSTRUCTION_FREE_SPEEDUP", enabled),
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
                self.assertTrue(session.setStatus.call_args_list[0].args[0].endswith(
                    ", ends {}, all done {}".format(
                        construction._formatEndTime(1000 + remaining),
                        construction._formatEndTime(1000 + total),
                    )
                ))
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
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(target)])),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=plan_result),
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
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
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(target)])),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=plan_result),
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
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

    async def test_cancel_at_city_selection_returns_none(self):
        session = MagicMock()
        with patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await construction.constructionList(session, None, None, []))

    async def test_cancel_inside_choose_places_returns_none(self):
        city = self._sample_city()
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        captured = {}

        async def fake_form(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            captured["info_fn"] = kwargs.get("info_fn")
            return None

        with (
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
        targets = [
            {"position": 0, "building": "townHall", "name": "Town Hall", "new": False, "level": 5, "upgradeTo": 6, "item": 0, "transport": None},
            {"position": 1, "building": "warehouse", "name": "Warehouse", "new": True, "level": 0, "upgradeTo": 2, "item": 1, "transport": None},
        ]
        plan_single = {"targets": [{"upgradeTo": 6, "requested": 6, "costs": [100, 0, 0, 0, 0], "missing": [0, 0, 0, 0, 0], "times": [60]}], "steps": [{"time": 60}]}
        session = MagicMock()

        # Cancel on order select (verifies persistent breadcrumb in info)
        with (
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(t) for t in targets])),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=plan_single),
            patch.object(construction, "tui_select", new_callable=AsyncMock, return_value=None) as mock_order,
        ):
            self.assertIsNone(await construction.constructionList(session, None, None, []))
        self.assertIn("City: Capital [10:20]", mock_order.call_args.kwargs["info"])
        self.assertIn("Queued: 2 building(s)", mock_order.call_args.kwargs["info"])

        # Cancel on consolidated missing-resource transport tui_form returns None cleanly
        missing_plan = {
            "targets": [{"upgradeTo": 6, "requested": 6, "costs": [9000, 0, 0, 0, 0], "missing": [4000, 0, 0, 0, 0], "times": [60]}],
            "steps": [{"time": 60}],
        }
        own = (["100", "101"], {"100": {"name": "Capital", "tradegood": 2}, "101": {"name": "WoodCity", "tradegood": 1}})
        wood_city = {"id": "101", "name": "WoodCity", "availableResources": [9000, 0, 0, 0, 0]}
        session.get = AsyncMock(return_value="<html></html>")
        with (
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "choose_places", new_callable=AsyncMock, return_value=(city, [dict(targets[0])])),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, return_value=missing_plan),
            patch.object(construction, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "getCity", return_value=wood_city),
            patch.object(construction, "tui_form", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await construction.constructionList(session, None, None, []))

    async def test_full_upgrade_and_new_building_round_trip(self):
        city = self._sample_city()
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

        # choose_places consolidated forms:
        # 1) upgrade pos 0 -> lv 7 with add_more=True
        # 2) select empty_plot 1 (action="new") -> triggers ground_options HTTP fetch
        # 3) build new building "7" (Warehouse) -> lv 2 (last slot, loop ends)
        form_seq = [
            {"action": "upgrade", "position": 0, "target_level": 7, "add_more": True},
            {"action": "new", "empty_plot": 1},
            {"building": "7", "target_level": 2},
        ]

        with (
            patch.object(construction, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "getCity", return_value=city),
            patch.object(construction, "ground_options", new_callable=AsyncMock, return_value=([offer], "REQ")),
            patch.object(construction, "getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, side_effect=fake_plan),
            patch.object(construction, "tui_form", new_callable=AsyncMock, side_effect=form_seq),
            patch.object(construction, "tui_select", new_callable=AsyncMock, return_value="time"),
            patch.object(construction, "tui_confirm", new_callable=AsyncMock, side_effect=[True, True]) as mock_confirm,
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
        # Verify persistent breadcrumbs on both confirmation dialogs
        for call in mock_confirm.call_args_list:
            self.assertIn("City: Capital [10:20]", call.kwargs["info"])
            self.assertIn("Order: time", call.kwargs["info"])
        mock_msg.assert_awaited_once()

        # Round-trip through prepare_constructionList
        own = (["100"], {"100": {"name": "Capital"}})
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        with (
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(construction, "getCityById", new_callable=AsyncMock, return_value=city),
            patch.object(construction, "buildable_buildings", new_callable=AsyncMock, return_value=([offer], "REQ")),
            patch.object(construction, "plan_steps", new_callable=AsyncMock, side_effect=fake_plan),
        ):
            prepared = await construction.prepare_constructionList(session, **clean_cfg)
        self.assertEqual(prepared, clean_cfg)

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

