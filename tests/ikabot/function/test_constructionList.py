import unittest
import json
import importlib
from unittest.mock import Mock, patch

from ikabot.function.constructionList import (
    _getFreeSpeedupParams,
    tryFreeBuildingSpeedup,
)

construction = importlib.import_module("ikabot.function.constructionList")


class TestFreeBuildingSpeedup(unittest.TestCase):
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

    def test_never_posts_premium_request_for_nonzero_cost(self):
        session = Mock()
        session.post.return_value = self._response(4)

        self.assertFalse(tryFreeBuildingSpeedup(session, "14075", {"position": 10}))
        self.assertEqual(session.post.call_count, 1)

    def test_never_posts_premium_request_for_any_nonzero_cost(self):
        for cost in (1, 20, 1500):
            with self.subTest(cost=cost):
                session = Mock()
                session.post.return_value = self._response(cost)

                self.assertFalse(
                    tryFreeBuildingSpeedup(session, "14075", {"position": 10})
                )
                self.assertEqual(session.post.call_count, 1)

    def test_never_posts_premium_request_for_nested_nonzero_cost(self):
        session = Mock()
        session.post.return_value = self._response_with_span(
            '<span class="ambrosiaIcon">20<span class="ambrosiaIcon">0</span></span>'
        )

        self.assertFalse(tryFreeBuildingSpeedup(session, "14075", {"position": 10}))
        self.assertEqual(session.post.call_count, 1)

    def test_posts_premium_request_for_zero_cost(self):
        session = Mock()
        session.post.side_effect = [self._response(0), self._response(0), "ok"]

        with patch.object(construction, "wait"):
            self.assertTrue(tryFreeBuildingSpeedup(session, "14075", {"position": 10}))
        self.assertEqual(session.post.call_count, 3)
        requests = [request.kwargs["params"] for request in session.post.call_args_list]
        self.assertEqual(requests[0]["view"], "buildingSpeedup")
        self.assertEqual(requests[1]["view"], "buildingSpeedup")
        self.assertEqual(requests[2]["action"], "Premium")

    def test_rechecks_cost_after_random_wait(self):
        session = Mock()
        current_cost = [0]
        session.post.side_effect = lambda **_: self._response(current_cost[0])

        def change_cost_during_wait(*_):
            self.assertEqual(session.post.call_count, 1)
            current_cost[0] = 20

        with patch.object(construction, "wait", side_effect=change_cost_during_wait) as mocked_wait:
            self.assertFalse(tryFreeBuildingSpeedup(session, "14075", {"position": 10}))

        mocked_wait.assert_called_once()
        self.assertEqual(session.post.call_count, 2)
        for request in session.post.call_args_list:
            self.assertEqual(request.kwargs["params"].get("view"), "buildingSpeedup")

    def test_rejects_invalid_popup_after_random_wait(self):
        for response in (
            "invalid response",
            self._response_with_span(""),
            self._response(0).replace("cityId=14075", "cityId=99999"),
            self._response(0).replace("position=10", "position=11"),
        ):
            with self.subTest(response=response):
                session = Mock()
                session.post.side_effect = [self._response(0), response]

                with patch.object(construction, "wait"):
                    self.assertFalse(tryFreeBuildingSpeedup(session, "14075", {"position": 10}))

                self.assertEqual(session.post.call_count, 2)
                for request in session.post.call_args_list:
                    self.assertEqual(request.kwargs["params"].get("view"), "buildingSpeedup")


class TestConstructionSpeedupOptIn(unittest.TestCase):
    def test_wait_and_total_follow_real_duration_and_speedup_opt_in(self):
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
                building = {"name": "Town hall", "level": 2, "completed": 1000 + remaining}
                active = {"cityName": "Athens", "position": [building]}
                finished = {"cityName": "Athens", "position": []}
                with (
                    patch.object(construction, "CONSTRUCTION_FREE_SPEEDUP", enabled),
                    patch.object(construction.time, "time", return_value=1000),
                    patch.object(construction, "getCity", side_effect=[active, finished, finished]),
                    patch.object(construction, "tryFreeBuildingSpeedup", return_value=speedup_result) as speedup,
                    patch.object(construction, "sendToBotDebug"),
                    patch.object(construction, "wait") as wait,
                ):
                    result = construction.waitForConstruction(session, "14075", 3, [600])

                self.assertIs(result, finished)
                self.assertEqual(speedup.call_count, expected_calls)
                wait.assert_called_once_with(expected_wait)
                self.assertTrue(session.setStatus.call_args_list[0].args[0].endswith(
                    " , ends {} , all done {}".format(
                        construction._formatEndTime(1000 + remaining),
                        construction._formatEndTime(1000 + total),
                    )
                ))
                if not enabled:
                    self.assertFalse(any(
                        "speedup" in call.args[0]
                        for call in session.setStatus.call_args_list
                    ))


class TestConstructionTimeUnits(unittest.TestCase):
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

    def _read(self, page, text):
        construction._time_units.clear()
        self.addCleanup(construction._time_units.clear)
        session = Mock()
        session.get.return_value = page
        row = '<td class="costs"><div>1</div></td><td class="costs">{}</td>'.format(text)
        return construction._parseConstructionTime(row, construction.getTimeUnits(session))

    def test_units_are_the_ones_of_the_game_page(self):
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
                self.assertEqual(self._read(page, text), seconds)

    def test_each_server_language_has_its_own_units(self):
        # the menu serves the command line for several accounts, which may play in different languages
        construction._time_units.clear()
        self.addCleanup(construction._time_units.clear)
        for server, day in (("fr", "j"), ("de", "T")):
            session = Mock(servidor=server)
            names = {"year": "Y", "month": "M", "day": day, "hour": "h", "minute": "m", "second": "s"}
            session.get.return_value = '"timeunits":{"short":%s}' % json.dumps(names)
            self.assertEqual(construction.getTimeUnits(session)[day], 86400)

    def test_unreadable_page_keeps_the_usual_letters(self):
        self.assertEqual(self._read("<html></html>", "1j 9h"), 86400 + 9 * 3600)
        self.assertEqual(self._read("<html></html>", "1D 9h"), 86400 + 9 * 3600)

