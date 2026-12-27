#! /usr/bin/env python3
# -*- coding: utf-8 -*-


import sys
import time
import traceback
import re

from ikabot.config import *
from ikabot.helpers.botComm import sendToBot
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.tui import Field, tui_form, tui_message
from ikabot.helpers.varios import getDateTime, timeStringToSec, wait
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.taskConfig import asBool, requireOwnCity


def is_collectable(row):
    progress_left = (
        re.search(r"smallright progress details([\S\s]*?)>([\S\s]*?)<", row)
        .group(2)
        .strip()
        .replace(",", "")
    )
    progress_right = (
        re.search(r"left small progress details([\S\s]*?)>([\S\s]*?)<", row)
        .group(2)
        .strip()
        .replace(",", "")
    )
    return "textLineThrough" not in row and progress_left == progress_right


async def collect_resource_favour(session, table, wine_city, earliest_wakeup_time):
    # literally just collect the first two tasks if they're done
    passive1 = table[0]
    passive2 = table[1]

    if is_collectable(passive1):
        taskId = re.search(r'taskId=([\S\s]*?)\\"', passive1).group(1)
        await session.post(
            f"action=CollectDailyTasksFavor&taskId={taskId}&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
        )
        await wait(1)

    if is_collectable(passive2):
        taskId = re.search(r'taskId=([\S\s]*?)\\"', passive2).group(1)
        await session.post(
            f"action=CollectDailyTasksFavor&taskId={taskId}&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
        )
        await wait(1)
    
    return earliest_wakeup_time


async def look(session, table, wine_city, earliest_wakeup_time):
    # collect if collectable, otherwise look at specified view then collect
    for r in table:
        if "textLineThrough" in r:  # already collected
            continue
        if "task_amount_28" in r:  # visit shop
            if is_collectable(r):
                await session.post(
                    f"action=CollectDailyTasksFavor&taskId=28&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
            else:
                await session.post(
                    f"view=premium&linkType=2&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
                await session.post(
                    f"action=CollectDailyTasksFavor&taskId=28&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)

        if "task_amount_27" in r:  # open inventory
            if is_collectable(r):
                await session.post(
                    f"action=CollectDailyTasksFavor&taskId=27&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
            else:
                await session.post(
                    f"view=inventory&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
                await session.post(
                    f"action=CollectDailyTasksFavor&taskId=27&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)

        if "task_amount_26" in r:  # look at highscore
            if is_collectable(r):
                await session.post(
                    f"action=CollectDailyTasksFavor&taskId=26&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
            else:
                await session.post(
                    f"view=highscore&showMe=1&backgroundView=city&currentCityId={wine_city}&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
                await session.post(
                    f"action=CollectDailyTasksFavor&taskId=26&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
    
    return earliest_wakeup_time


async def capture_runs(session, table, wine_city, earliest_wakeup_time):
    # divide number of point by 115, take top integer, invoke autopirate for that many runs, collect bonus
    return earliest_wakeup_time


async def donate_wood(session, table, wine_city, earliest_wakeup_time):
    # find city with most wood and donate number of it to lux resource or wood production (randomly chosen), collect bonus
    return earliest_wakeup_time


async def stay_online_30_mins(session, table, wine_city, earliest_wakeup_time):
    # collect if possible, otherwise earliest wake time is 31 mins from now, then it will be collected in the next pass
    for r in table:
        if "textLineThrough" in r:  # already collected
            continue
        if "task_amount_23" in r:  # stay online for 30 mins
            if is_collectable(r):
                await session.post(
                    f"action=CollectDailyTasksFavor&taskId=23&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
                )
                await wait(1)
            else:
                earliest_wakeup_time = (
                    31 * 60 if 31 * 60 < earliest_wakeup_time else earliest_wakeup_time
                )
    return earliest_wakeup_time


async def complete_tasks(session, table, wine_city, earliest_wakeup_time):
    # collect any still collectable tasks, this one should always run last
    for row in table:
        if is_collectable(row):
            taskId = re.search(r'taskId=([\S\s]*?)\\"', row).group(1)
            await session.post(
                f"action=CollectDailyTasksFavor&taskId={taskId}&ajax=1&backgroundView=city&currentCityId={wine_city}&templateView=dailyTasks&actionRequest={actionRequest}&ajax=1"
            )
            await wait(1)
    return earliest_wakeup_time


TASK_FUNCTIONS = {
    "resource": collect_resource_favour,
    "look": look,
    "online": stay_online_30_mins,
    "complete": complete_tasks,
}
# names shown in the menu, also accepted in a config (configs saved before the short keys)
TASK_NAMES = {
    "resource": "Collect resource favour",
    "look": "Look at highscore/shop/inventory",
    "online": "Stay online for 30 mins",
    "complete": "Complete 2/all tasks",
}
OLD_TASK_NAMES = dict((name, key) for key, name in TASK_NAMES.items())
OLD_TASK_NAMES["Look at hightscore/shop/inventory"] = "look"


def cinema_seconds_left(html, feature, remaining_time_str):
    """Seconds until a cinetheatre feature can be watched again. The countdown text
    drops the hours and minutes once there are days left (e.g. "2D 0hs"), so the
    exact countdown from the view data is used when it is there"""
    countdown = re.search(rf'"js_nextPossible{feature}":\{{"countdown":\{{([^}}]*)\}}', html)
    if countdown:
        current = re.search(r'"currentdate":(\d+)', countdown.group(1))
        end = re.search(r'"enddate":(\d+)', countdown.group(1))
        if current and end:
            return int(end.group(1)) - int(current.group(1))
    return timeStringToSec(remaining_time_str)


async def prepare_loginDaily(session, wine_city, wood_city=None, luxury_city=None, favour_tasks=None, collect_ambrosia=False):
    """Checks the config of a loginDaily task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    wine_city : int or str
        id of the city that gets the daily login bonus wine and where the favour tasks are done
    wood_city : int or str
        id of the city where the cinetheatre wood bonus is activated, None skips it
    luxury_city : int or str
        id of the city where the cinetheatre luxury good bonus is activated, None skips it
    favour_tasks : list or str
        keys of TASK_FUNCTIONS (the menu names are accepted too), or "all"
    collect_ambrosia : bool

    Returns
    -------
    config : dict
    """

    async def city_id(value, name):
        if isinstance(value, dict):  # a city saved by an older version of the menu
            value = value.get("id")
        return await requireOwnCity(session, value, name)

    if favour_tasks is None:
        favour_tasks = []
    elif isinstance(favour_tasks, str) and favour_tasks.strip().lower() == "all":
        favour_tasks = list(TASK_FUNCTIONS)
    if not isinstance(favour_tasks, (list, tuple)):
        raise ValueError('favour_tasks must be a list of tasks or "all", got {!r}'.format(favour_tasks))
    tasks = []
    for name in favour_tasks:
        if not isinstance(name, str):
            raise ValueError(
                "favour_tasks: unknown task {!r}, use {}".format(name, ", ".join(TASK_FUNCTIONS))
            )
        key = OLD_TASK_NAMES.get(name, name.strip().lower())
        if key not in TASK_FUNCTIONS:
            raise ValueError(
                "favour_tasks: unknown task {!r}, use {}".format(name, ", ".join(TASK_FUNCTIONS))
            )
        if key not in tasks:
            tasks.append(key)
    if "complete" in tasks:
        tasks.remove("complete")
        tasks.append("complete")

    return {
        "wine_city": await city_id(wine_city, "wine_city"),
        "wood_city": None if wood_city is None else await city_id(wood_city, "wood_city"),
        "luxury_city": None if luxury_city is None else await city_id(luxury_city, "luxury_city"),
        "favour_tasks": tasks,
        "collect_ambrosia": asBool(collect_ambrosia, "collect_ambrosia"),
    }


@task("loginDaily", prepare=prepare_loginDaily, prepare_in_menu=True)
async def do_it(session, wine_city, wood_city=None, luxury_city=None, favour_tasks=None, collect_ambrosia=False):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    wine_city : str
        city id
    wood_city : str
        city id, or None
    luxury_city : str
        city id, or None
    favour_tasks : list
        keys of TASK_FUNCTIONS
    collect_ambrosia : bool
    """
    favour_tasks = favour_tasks or []
    info = "\nI enter every day\n"
    setInfoSignal(session, info)
    message_sent = False
    last_error_msg = None
    
    while True:
        try:
            (ids, cities) = await getIdsOfCities(session)
            # never sleep a full day, so the daily bonus streak is not lost
            earliest_wakeup_time = 12 * 60 * 60
            # collect daily bonus wine
            html = await session.post(city_url + str(wine_city))
            url = "action=AvatarAction&function=giveDailyActivityBonus&dailyActivityBonusCitySelect={0}&startPageShown=1&detectedDevice=1&autoLogin=on&cityId={0}&activeTab=multiTab2&backgroundView=city&currentCityId={0}&actionRequest={1}&ajax=1".format(
                wine_city, actionRequest
            )
            await session.post(url)

            def get_remaining_time_cinetheatre(features):
                ewt = 999999999
                for i, feature in enumerate(["Resource", "Tradegood", "Favour"]):
                    if features[i] and f"js_nextPossible{feature}" in features[i]:
                        remaining_time_str = re.search(
                            rf'js_nextPossible{feature}\\">([\S\s]*?)<', features[i]
                        )
                        assert (
                            remaining_time_str
                        ), f"Could not get remaining time for {feature} cultural feature"
                        remaining_time_str = remaining_time_str.group(1).strip()
                        sec_to_wait = (
                            cinema_seconds_left(html, feature, remaining_time_str) + 60
                        )  # add 60s because of rounding errors, html is the cinema view just loaded
                        ewt = sec_to_wait if sec_to_wait < ewt else ewt
                return ewt

            # collect wood cultural bonus
            if wood_city:
                html = await session.post(city_url + str(wood_city))
                html = await session.post(
                    f"view=cinema&visit=1&currentCityId={wood_city}&backgroundView=city&actionRequest={actionRequest}&ajax=1"
                )
                features = (
                    html.split('id=\\"VideoRewards\\"')[1].split("ul>")[0].split("li>")
                )
                features = [f for f in features if "form" in f or "js_nextPossible" in f]
                if "js_nextPossibleResource" in features[0]:
                    earliest_wakeup_time = (
                        get_remaining_time_cinetheatre(features)
                        if get_remaining_time_cinetheatre(features) < earliest_wakeup_time
                        else earliest_wakeup_time
                    )
                else:
                    videoId = re.search(
                        r'name=\\"videoId\\"\s*value=\\"(\d+)\\"', features[0]
                    )
                    assert videoId, "Could not find a match for videoId in html"
                    videoId = videoId.group(1)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=requestBonus&bonusId=51&videoId={str(videoId)}&backgroundView=city&currentCityId={wood_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )
                    session.setStatus("Waiting 55s to watch video for wood bonus")
                    await wait(55)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=watchVideo&videoId={str(videoId)}&backgroundView=city&currentCityId={wood_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )

            await wait(1)

            # collect luxury good cultural bonus
            if luxury_city:
                html = await session.post(city_url + str(luxury_city))
                html = await session.post(
                    f"view=cinema&visit=1&currentCityId={luxury_city}&backgroundView=city&actionRequest={actionRequest}&ajax=1"
                )
                features = (
                    html.split('id=\\"VideoRewards\\"')[1].split("ul>")[0].split("li>")
                )
                features = [f for f in features if "form" in f or "js_nextPossible" in f]
                if "js_nextPossibleTradegood" in features[1]:
                    earliest_wakeup_time = (
                        get_remaining_time_cinetheatre(features)
                        if get_remaining_time_cinetheatre(features) < earliest_wakeup_time
                        else earliest_wakeup_time
                    )
                else:
                    videoId = re.search(
                        r'name=\\"videoId\\"\s*value=\\"(\d+)\\"', features[1]
                    )
                    assert videoId, "Could not find a match for videoId in html"
                    videoId = videoId.group(1)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=requestBonus&bonusId=52&videoId={str(videoId)}&backgroundView=city&currentCityId={luxury_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )
                    session.setStatus("Waiting 55s to watch video for luxury good bonus")
                    await wait(55)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=watchVideo&videoId={str(videoId)}&backgroundView=city&currentCityId={luxury_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )

            await wait(1)

            # collect favour cultural bonus
            favour_cinetheater_city = None
            if wood_city:
                favour_cinetheater_city = wood_city
            if luxury_city:
                favour_cinetheater_city = luxury_city
            if favour_cinetheater_city:
                html = await session.post(city_url + str(favour_cinetheater_city))
                html = await session.post(
                    f"view=cinema&visit=1&currentCityId={favour_cinetheater_city}&backgroundView=city&actionRequest={actionRequest}&ajax=1"
                )
                features = (
                    html.split('id=\\"VideoRewards\\"')[1].split("ul>")[0].split("li>")
                )
                features = [f for f in features if "form" in f or "js_nextPossible" in f]
                if "js_nextPossibleFavour" in features[2]:
                    earliest_wakeup_time = (
                        get_remaining_time_cinetheatre(features)
                        if get_remaining_time_cinetheatre(features) < earliest_wakeup_time
                        else earliest_wakeup_time
                    )
                else:
                    videoId = re.search(
                        r'name=\\"videoId\\"\s*value=\\"(\d+)\\"', features[2]
                    )
                    assert videoId, "Could not find a match for videoId in html"
                    videoId = videoId.group(1)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=requestBonus&bonusId=53&videoId={str(videoId)}&backgroundView=city&currentCityId={favour_cinetheater_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )
                    session.setStatus(
                        "Waiting 55s to watch video for favour cultural bonus"
                    )
                    await wait(55)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=watchVideo&videoId={str(videoId)}&backgroundView=city&currentCityId={favour_cinetheater_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )

            # collect Imaginación divina ambrosia video bonus
            if collect_ambrosia:
                html = await session.post(city_url + str(wine_city))
                html = await session.post(
                    f"view=cinema&visit=1&currentCityId={wine_city}&backgroundView=city&actionRequest={actionRequest}&ajax=1"
                )
                features = (
                    html.split('id=\\"VideoRewards\\"')[1].split("ul>")[0].split("li>")
                )
                features = [f for f in features if "form" in f or "js_nextPossible" in f]
                if len(features) > 3 and "js_nextPossibleAmbrosia" in features[3]:
                    remaining_time_str = re.search(
                        r'js_nextPossibleAmbrosia\\">([\S\s]*?)<', features[3]
                    )
                    if remaining_time_str:
                        remaining_time_str = remaining_time_str.group(1).strip()
                        sec_to_wait = cinema_seconds_left(html, "Ambrosia", remaining_time_str) + 60
                        earliest_wakeup_time = (
                            sec_to_wait if sec_to_wait < earliest_wakeup_time else earliest_wakeup_time
                        )
                elif len(features) > 3 and "form" in features[3]:
                    videoId = re.search(
                        r'name=\\"videoId\\"\s*value=\\"(\d+)\\"', features[3]
                    )
                    assert videoId, "Could not find a match for videoId in ambrosia html"
                    videoId = videoId.group(1)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=requestBonus&bonusId=54&videoId={str(videoId)}&backgroundView=city&currentCityId={wine_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )
                    session.setStatus("Waiting 55s to watch video for ambrosia bonus")
                    await wait(55)
                    await session.post(
                        f"view=noViewChange&action=AdVideoRewardAction&function=watchVideo&videoId={str(videoId)}&backgroundView=city&currentCityId={wine_city}&templateView=cinema&actionRequest={actionRequest}&ajax=1"
                    )

            # get waiting times for all three cinetheatre features.

            await wait(1)

            if wood_city or luxury_city or favour_cinetheater_city:
                html = await session.post(city_url + str(wine_city))
                html = await session.post(
                    f"view=cinema&visit=1&currentCityId={wine_city}&backgroundView=city&actionRequest={actionRequest}&ajax=1"
                )
                features = (
                    html.split('id=\\"VideoRewards\\"')[1].split("ul>")[0].split("li>")
                )
                features = [f for f in features if "form" in f or "js_nextPossible" in f]
                earliest_wakeup_time = (
                    get_remaining_time_cinetheatre(features)
                    if get_remaining_time_cinetheatre(features) < earliest_wakeup_time
                    else earliest_wakeup_time
                )

            await wait(1)

            # do favour tasks in wine city
            for task_name in favour_tasks:
                if task_name not in TASK_FUNCTIONS:
                    continue
                html = await session.post(city_url + str(wine_city))
                html = await session.post(
                    f"view=dailyTasks&backgroundView=city&currentCityId={wine_city}&actionRequest={actionRequest}&ajax=1"
                )
                # check if favour is full
                current_match = re.search(r'"currentFavor":\s*(\d+)', html)
                limit_match = re.search(r'"favorLimit":\s*(\d+)', html)
                assert current_match and limit_match, "Can not obtain current favour amount"
                if int(current_match.group(1)) >= int(limit_match.group(1)):
                    # send notification we are full on favour
                    if not message_sent:
                        await sendToBot(session, "Favour was not collected as you are full on it")
                        message_sent = (
                            True  # we don't want to spam the message, only once is enough
                        )
                    break
                message_sent = False
                rows = [
                    row
                    for row in re.findall(r"<tr([\S\s]*?)tr>", html)
                    if "task_row_" in row
                ]
                earliest_wakeup_time = await TASK_FUNCTIONS[task_name](session, rows, wine_city, earliest_wakeup_time)
                match = re.search(
                    r'"dailyTasksCountdown":{"countdown":{"enddate":(\d+),"currentdate":(\d+),"timeout_ajax',
                    html,
                )
                assert match, "Can not get remaning daily tasks time"
                sec_remaining = (int(match.group(1)) - int(match.group(2))) - 600
                if sec_remaining < 60:
                    # about 10 minutes or less to the reset, wake up right after it
                    sec_remaining += 600 + 60
                earliest_wakeup_time = (
                    sec_remaining
                    if sec_remaining < earliest_wakeup_time
                    else earliest_wakeup_time
                )

            # find capital and get ambro bonus from fountain if it's active
            for id in ids:
                html = await session.post(city_url + str(id))
                if 'class="fountain' in html:  # is capital
                    if 'class="fountain_active' in html:  # foutain is active
                        url = "action=AmbrosiaFountainActions&function=collect&backgroundView=city&currentCityId={0}&templateView=ambrosiaFountain&actionRequest={1}&ajax=1".format(
                            id, actionRequest
                        )
                        await session.post(url)
                    break
                await wait(1)
            earliest_wakeup_time = abs(
                earliest_wakeup_time
            )  # safety net, a negative wait would make the loop run without pause
            last_error_msg = None
            session.setStatus(
                f"Last activity @{getDateTime()}, next activity @{getDateTime(time.time()+earliest_wakeup_time)}"
            )
            await wait(earliest_wakeup_time, 20)
        except Exception as e:
            if type(e).__name__ == "SessionExpiredError":
                raise
            msg = "Error in:\n{}\nCause:\n{}".format(info, traceback.format_exc())
            if msg != last_error_msg:  # don't resend the same error on every retry
                await sendToBot(session, msg)
                last_error_msg = msg
            session.setStatus(f"Error @{getDateTime()}, retrying every 20 min (see the bot message)")
            await wait(20 * 60, 20)  # wait 20 minutes before retrying if there's an error


@configurator
async def loginDaily(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : list
    """
    try:
        ids, cities = await getIdsOfCities(session)
        city_opts = format_city_choices(ids, cities)
        if not city_opts:
            await tui_message(
                "Login Daily",
                "No own cities found.",
                level="warning",
            )
            return None

        task_choices = [(k, TASK_NAMES[k]) for k in TASK_FUNCTIONS.keys()]

        form = await tui_form(
            "Login Daily",
            [
                Field(
                    "wine_city",
                    "Daily bonus wine city",
                    kind="select",
                    default=city_opts[0][0],
                    choices=city_opts,
                ),
                Field(
                    "cinetheatre",
                    "Activate cinetheatre bonus",
                    kind="bool",
                    default=True,
                ),
                Field(
                    "wood_city",
                    "Cinetheatre wood city",
                    kind="select",
                    default=city_opts[0][0],
                    choices=city_opts,
                    indent=2,
                    visible_when=lambda v: v["cinetheatre"],
                ),
                Field(
                    "luxury_city",
                    "Cinetheatre luxury city",
                    kind="select",
                    default=city_opts[0][0],
                    choices=city_opts,
                    indent=2,
                    visible_when=lambda v: v["cinetheatre"],
                ),
                Field(
                    "collect_ambrosia",
                    "Collect Divine Imagination ambrosia",
                    kind="bool",
                    default=True,
                ),
                Field(
                    "collect_favour",
                    "Collect daily favour automatically",
                    kind="bool",
                    default=True,
                ),
                Field(
                    "favour_tasks",
                    "Favour tasks",
                    kind="multi_select",
                    choices=task_choices,
                    default=list(TASK_FUNCTIONS.keys()),
                    indent=2,
                    visible_when=lambda v: v["collect_favour"],
                ),
            ],
            subtitle="Configure daily login wine, cinetheatre, ambrosia, and favour tasks.",
            submit_label="Start Login Daily",
        )
        if form is None:
            return None

        wine_city_id = form["wine_city"]
        use_cinetheatre = bool(form["cinetheatre"])
        wood_city_id = form["wood_city"] if use_cinetheatre else None
        luxury_city_id = form["luxury_city"] if use_cinetheatre else None
        collect_ambrosia = bool(form["collect_ambrosia"])

        favour_tasks = []
        if form["collect_favour"]:
            favour_tasks = list(form["favour_tasks"] or [])
            if "complete" in favour_tasks:
                favour_tasks.remove("complete")
                favour_tasks.append("complete")

        def _city_name(cid):
            return cities.get(cid, {}).get("name", cid)

        summary_lines = [
            f"Daily bonus wine city: {_city_name(wine_city_id)}",
            f"Cinetheatre wood city: {_city_name(wood_city_id) if wood_city_id else 'Disabled'}",
            f"Cinetheatre luxury city: {_city_name(luxury_city_id) if luxury_city_id else 'Disabled'}",
            f"Divine Imagination ambrosia: {'Enabled' if collect_ambrosia else 'Disabled'}",
            f"Favour tasks: {', '.join(TASK_NAMES[k] for k in favour_tasks) if favour_tasks else 'Disabled'}",
        ]
        await tui_message(
            "Login Daily",
            "Daily login automation configured:\n\n" + "\n".join(summary_lines),
            level="success",
        )
    except KeyboardInterrupt:
        return None

    return {
        "session": session,
        "wine_city": wine_city_id,
        "wood_city": wood_city_id,
        "luxury_city": luxury_city_id,
        "favour_tasks": favour_tasks,
        "collect_ambrosia": collect_ambrosia,
    }
