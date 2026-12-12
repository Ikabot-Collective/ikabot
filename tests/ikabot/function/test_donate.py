import unittest
from unittest.mock import MagicMock, patch

from ikabot.function.donate import donation_amount, prepare_donate

OWN = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})


def info(resource_upgrading=False, tradegood_upgrading=False):
    return {
        "islandId": "77", "woodOnInventory": 0,
        "resource": {"name": "Saw mill", "upgrading": resource_upgrading, "endUpgradeTime": 3600 if resource_upgrading else 0},
        "tradegood": {"name": "Quarry", "upgrading": tradegood_upgrading, "endUpgradeTime": 7200 if tradegood_upgrading else 0},
    }


@patch("ikabot.function.donate.donation_info", return_value=info())
@patch("ikabot.function.donate.getCityById", return_value={"id": "111", "name": "Alpha", "availableResources": [5000, 0, 0, 0, 0]})
@patch("ikabot.helpers.taskConfig.getIdsOfCities", return_value=OWN)
class TestPrepareDonate(unittest.TestCase):
    def test_a_number_or_all_or_half_of_the_wood(self, *_):
        self.assertEqual(prepare_donate(MagicMock(), city_id=111, type="wood", amount="1000"),
                         {"city_id": "111", "type": "resource", "amount": 1000})
        self.assertEqual(prepare_donate(MagicMock(), city_id=111, type="tradegood", amount="All")["amount"], "all")
        self.assertEqual((donation_amount("all", 5001), donation_amount("half", 5001), donation_amount(300, 5001)), (5001, 2500, 300))

    def test_rejects_what_cannot_be_donated(self, _ids, _city, mock_info):
        bad = [
            (dict(type="gold", amount=10), 'type must be "resource"'),
            (dict(type="resource"), 'amount is needed'),
            (dict(type="resource", amount=0), "amount must be at least 1"),
            (dict(type="resource", amount=6000), "Alpha has 5.000 wood, asked to donate 6.000"),
            (dict(type="resource", amount=10, city_id=999), "999 is not one of your cities"),
        ]
        for config, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    prepare_donate(MagicMock(), **dict(dict(city_id=111), **config))
        mock_info.return_value = info(tradegood_upgrading=True)
        with self.assertRaisesRegex(ValueError, "the Quarry of Alpha is being upgraded"):
            prepare_donate(MagicMock(), city_id=111, type="tradegood", amount=10)


if __name__ == "__main__":
    unittest.main()
