# CLI task reference

The settings each task accepts when it is started from the command line. See [Command-line tasks](Command-Line-Tasks) for how to start them.

Settings without a default are required. City ids can be listed with `ikabot --cities` (see [Finding your city ids](Command-Line-Tasks#finding-your-city-ids)). The examples use bash quoting; on Windows PowerShell put the config in a file and use `--config=@file.json`.

| Task | Menu entry | Needs a config |
|---|---|---|
| [`alertAttacks`](#alertattacks) | Alerts / Notifications > Alert attacks | no |
| [`alertLowWine`](#alertlowwine) | Alerts / Notifications > Alert wine running out | yes |
| [`activateMiracle`](#activatemiracle) | Activate miracle | yes |
| [`activateShrine`](#activateshrine) | Activate Shrine | yes |
| [`attackBarbarians`](#attackbarbarians) | Attack / Grind barbarians > Simple Attack | yes |
| [`autoBarbarians`](#autobarbarians) | Attack / Grind barbarians > Auto Grind | yes |
| [`autoPirate`](#autopirate) | Auto-Pirate | yes |
| [`buyResources`](#buyresources) | Marketplace > Buy resources | yes |
| [`constructionList`](#constructionlist) | Construction list | yes |
| [`consolidateResources`](#consolidateresources) | Consolidate resources | yes |
| [`distributeResources`](#distributeresources) | Distribute resources | yes |
| [`dumpWorld`](#dumpworld) | Dump / Monitor world > Dump & Search world | no |
| [`donate`](#donate) | Donate > Donate once | yes |
| [`donationBot`](#donationbot) | Donate > Donate automatically | yes |
| [`loginDaily`](#logindaily) | Login daily | yes |
| [`modifyAcademyWorkers`](#modifyacademyworkers) | Set Workers > Academy | no |
| [`modifyProduction`](#modifyproduction) | Set Workers > Production | no |
| [`modifyTempleWorkers`](#modifytempleworkers) | Set Workers > Temple | no |
| [`research`](#research) | Research > Conduct experiment / Conduct automatically | no |
| [`resourceTransportManager`](#resourcetransportmanager) | Not in the main menu: Options / Settings > Load custom ikabot module, with its file | yes |
| [`searchForIslandSpaces`](#searchforislandspaces) | Dump / Monitor world > Monitor islands | yes |
| [`sellResources`](#sellresources) | Marketplace > Sell resources | yes |
| [`sendResources`](#sendresources) | Send resources | yes |
| [`tavernManager`](#tavernmanager) | Set Workers > Tavern > Equilibrium mode | yes |
| [`trainArmy`](#trainarmy) | Military actions > Train Army | yes |
| [`trainSpies`](#trainspies) | Military actions > Train Spies | yes |
| [`UpgradeUnits`](#upgradeunits) | Military actions > Upgrade Army | yes |
| [`webServer`](#webserver) | Ikabot Web Server | no |

The other tasks are being adapted. Until then they can be started with the config saved from **Manage running tasks**, but they do not check it before starting.

---

## alertAttacks

Checks for incoming attacks and sends an alert to Telegram/Discord for each new one. From Telegram, answering `<pid>:1` to the alert puts the account in vacation mode.

| Setting | Type | Default | Values |
|---|---|---|---|
| `minutes` | number | `20` | How often to check, in minutes. At least `3`. |

Needs a Telegram or Discord bot set up (Options / Settings > Notifications).

```bash
ikabot --task=alertAttacks
ikabot --task=alertAttacks --config='{"minutes": 10}'
```

Status in Manage running tasks: `Every 20 min, last check 14:32`, or `Every 20 min, check failed at 14:32`.

## alertLowWine

Alerts when a city with a tavern will run out of wine in less than the given hours, and can send wine to it from the wine-producing city with the most wine. Checks every 60 minutes.

| Setting | Type | Default | Values |
|---|---|---|---|
| `hours` | number | — | Alert when the wine lasts less than this many hours. At least `1`. |
| `auto_transfer` | yes/no | `false` | Send wine automatically to the city that is running out. Accepts `true`/`false` or `"y"`/`"n"`. |
| `transfer_amount` | number | `0` | Wine to send each time. At least `1` when `auto_transfer` is on. |

Needs a Telegram or Discord bot set up.

```bash
ikabot --task=alertLowWine --config='{"hours": 6}'
ikabot --task=alertLowWine --config='{"hours": 6, "auto_transfer": true, "transfer_amount": 5000}'
```

Status: `Every 60 min, last check 14:32`.

## activateMiracle

Activates the miracle of an island where one of your cities has a temple, again and again: each time it waits until the miracle can be activated. When you have temples on several islands with the same miracle, the task uses the one with the highest level, and checks the levels again before each activation.

| Setting | Type | Default | Values |
|---|---|---|---|
| `wonder` | number or name | — | The miracle, by its god: `1` or `"hephaistos"`, `2` `"hades"`, `3` `"demeter"`, `4` `"athene"`, `5` `"hermes"`, `6` `"ares"`, `7` `"poseidon"`, `8` `"colossus"`. These numbers are the same in every world and language; they are not the numbers of the menu's list. |
| `iterations` | number | `1` | How many times to activate it. For "always", use a large number such as `100`. |

One of your cities with a temple must be on an island with that miracle:
`none of your cities with a temple is on an island with the ares wonder. Your wonders: hermes = Temple of Hermes (level 3), athene = Temple of Athene (level 2)`

```bash
# Hermes, once
ikabot --task=activateMiracle --config='{"wonder": "hermes"}'
# Athene, every time it is available
ikabot --task=activateMiracle --config='{"wonder": 4, "iterations": 100}'
```

Status: `Miracle Temple of Athene is activated. Available at: 2026-11-15_11-36-37` while it waits, `Activated Temple of Athene (level 2, Alpha) @..., iterations left: 99` after each activation.

## activateShrine

Activates gods at the Shrine of Olympus. Each god costs 100 favor; when there is not enough favor, the task waits and tries again every 3 hours.

| Setting | Type | Default | Values |
|---|---|---|---|
| `godids` | list of numbers | — | The gods to activate: `1` Pan (wood), `2` Dionysus (wine), `3` Tyche (marble), `4` Plutus (gold), `5` Theia (crystal), `6` Hephaestus (sulfur). |
| `mode` | number | — | `1` activate them a number of times in a row, `2` activate them again every 72 hours, `3` both: a number of times in a row, then every 72 hours. |
| `times` | number | `0` | How many times in a row, from `1` to `10`. Not used in mode `2`. |

One of your cities must have the Shrine of Olympus.

```bash
# Dionysus and Plutus, once
ikabot --task=activateShrine --config='{"godids": [2, 4], "mode": 1, "times": 1}'
# Pan, every 72 hours
ikabot --task=activateShrine --config='{"godids": [1], "mode": 2}'
```

Status: `Activated Dionysus, Plutus @2026-10-31_14-32-05, current favor: 340`, or `Not enough favor @..., re-trying in 3h.`

## attackBarbarians

Attacks the barbarians of an island in rounds, and can collect what is left once their wall is destroyed. The task reads the island, the city, the barbarians and the ships when it starts, and waits for the right moment to send each round.

| Setting | Type | Default | Values |
|---|---|---|---|
| `island_id` | island id or `"X:Y"` | — | The island of the barbarians. |
| `city_id` | city id | — | One of your cities. The troops leave from it. |
| `plan` | list | — | The rounds, see below. |

Each round of `plan`:

| Setting | Values |
|---|---|
| `round` | The battle round it joins. Exactly one round `1`; the others go in round `2` or later, every battle round is 15 minutes. |
| `units` | The units to send, by id or by their name in the game, e.g. `{"303": 50}`. |
| `ships` | Ships for the barbarians' resources in this round. `0` by default. All the rounds together cannot use more ships than the account has. |
| `loot` | `true` only in the last entry: the troops that collect the remaining resources after the battle (they need to destroy the wall). It takes no `round` or `ships`. |

The city must have the units: all the rounds together cannot send more than it has. An unknown unit lists the city's units:
`plan[0].units 'catapultx' is not a unit of the city. Units: 303 = Hoplite, 308 = Steam Giant, 315 = Spearman, ...`

```bash
# 50 hoplites in round 1, 20 more in round 3, then 10 spearmen collect the resources
ikabot --task=attackBarbarians --config='{"island_id": "50:60", "city_id": 1111, "plan": [{"round": 1, "units": {"303": 50}, "ships": 2}, {"round": 3, "units": {"303": 20}}, {"loot": true, "units": {"315": 10}}]}'
```

Status: `Barbarians [50:60]: waiting to send round 1` while it waits, `Collecting the resources of the barbarians [50:60]`, and `Attack on the barbarians [50:60] finished @...` at the end.

## autoBarbarians

Attacks the barbarians of an island again and again with the waves of a scheme, and collects their resources after each battle. For every attack it uses the part of the scheme for the barbarians' level at that moment, and it stops when they reach a level the scheme does not cover, when the ships are missing for too long or when the city lacks the troops.

| Setting | Type | Default | Values |
|---|---|---|---|
| `island_id` | island id or `"X:Y"` | — | The island of the barbarians. |
| `city_id` | city id | — | One of your cities. The troops leave from it. |
| `schematic` | text or list | `"default"` | `"default"` is the menu's scheme, for levels 1 to 39. A list is your own scheme, see below. |
| `float_city_id` | city id | `null` | One of your cities on that island. Only for a scheme that sends units from it (`"from_float": true`). |
| `send_notifications` | yes/no | `true` | Telegram/Discord messages when each attack starts and when the grind stops. |

Before it starts, the task checks that the barbarians' current level is in the scheme and that the city has every unit the scheme uses:
`the barbarians of 50:60 are level 45, the schematic covers levels 1-9, 10-19, 20-29, 30-39`

Your own scheme is a list with one entry per range of levels, like the default one:

```json
[{"level": [1, 9],
  "looting": {"from_float": false, "units": {"302": 1}},
  "waves": {"1": {"send": [{"from_float": false, "units": {"302": 90, "304": 21}}]}},
  "needed_units": {"main": {"302": 90, "304": 21}}}]
```

`level` is one level or `[from, to]`. `waves` are the battle rounds, by number; each one sends one or more groups of units. `needed_units` is what the city (`main`) and the city on the island (`float`) must have to start an attack; without it, it is every unit the waves send.

```bash
# the default scheme
ikabot --task=autoBarbarians --config='{"island_id": "50:60", "city_id": 1111}'
```

Status: `waiting for availability of (12) boats` while it waits for ships, `Waiting for round (round: 1)` and `Looting remaining resources` during each attack.

## autoPirate

Does pirate missions from the pirate fortress, one after the other, and solves the captcha of each one.

| Setting | Type | Default | Values |
|---|---|---|---|
| `pirateCount` | number | — | How many missions to do. At least `1`. |
| `pirateMissionChoice` | number | — | The mission, when there is no schedule: `1` 2m 30s, `2` 7m 30s, `3` 15m, `4` 30m, `5` 1h, `6` 2h, `7` 4h, `8` 8h, `9` 16h. |
| `pirateSchedule` | yes/no | `false` | Do a different mission by day and by night. Accepts `true`/`false` or `"y"`/`"n"`. |
| `pirateMissionDayChoice` | number | — | The mission at daytime, `1` to `9`. Required with a schedule. |
| `pirateMissionNightChoice` | number | — | The mission at night, `1` to `9`. Required with a schedule. |
| `dayStart`, `dayEnd` | hour | `10`, `18` | Daytime hours, from `0` to `23`. Only used with a schedule. |
| `nightStart`, `nightEnd` | hour | `19`, `9` | Night hours, from `0` to `23`. Outside both ranges the task waits. Only used with a schedule: without one, the task runs at any hour. |
| `autoConvert` | yes/no | `false` | Convert capture points to crew strength after each mission. |
| `convertPerMission` | number or `"all"` | `0` | Capture points to convert each time. |
| `maxRandomWaitingTime` | number | `0` | Up to this many extra random seconds between missions. |

One of your cities must have a pirate fortress able to do the chosen missions (the hardest one, with a schedule). Missions are shared by the whole account, so only one `autoPirate` can run per account:

```bash
ikabot --task=autoPirate --config='{"pirateCount": 1, "pirateMissionChoice": 1}'
# {"status": "error", "error": "autoPirate is already running for this account (pid 20840)", "task": "autoPirate"}
```

A mission started by hand in the game does not block the task: it waits for it to end and then starts its own.

```bash
# 50 missions of 7m 30s, converting all points, with up to 60 random seconds between missions
ikabot --task=autoPirate --config='{"pirateCount": 50, "pirateMissionChoice": 2, "autoConvert": true, "convertPerMission": "all", "maxRandomWaitingTime": 60}'
# 15m missions from 10 to 18, 1h missions from 19 to 9
ikabot --task=autoPirate --config='{"pirateCount": 100, "pirateSchedule": true, "pirateMissionDayChoice": 3, "pirateMissionNightChoice": 5}'
```

Status: `Pirating for 50 more runs`, `Resolving captcha 1/20`, or `Outside of scheduled hours, waiting for the next range`.

## buyResources

Buys a resource from other players' offers in range of your trading post, the cheapest first. Before each purchase the task reads the offers again, so it buys at the prices of that moment. It ends when it bought everything, or when no offer matches any more.

| Setting | Type | Default | Values |
|---|---|---|---|
| `city_id` | city id | — | One of your cities with a trading post. The resources travel to it. |
| `resource` | text or number | — | `wood`, `wine`, `marble`, `crystal` or `sulfur` (or `0` to `4`). |
| `amount` | number | — | How much to buy. At least `1`. |
| `max_price` | number | `null` | Highest price per unit. `null` pays what the offers ask. |
| `seller_player` | text | `null` | Buy only from this player, by name. |
| `seller_city` | text | `null` | Buy only from this city, by name, as the trading post shows it. |

Before it starts, the task checks that the amount fits in the city's warehouse, that the matching offers add up to it and that your gold pays for it:
`the marble offers at or below 18 gold in range of Alpha add up to 400, asked to buy 3.000`

It never pays more than `max_price`, also when a seller raised the price after the offers were read, and never buys more than your gold pays for. When the offers run out, the gold is not enough or the game rejects a purchase, it stops and sends a Telegram/Discord message.

The menu saves as `max_price` the highest price of the offers it showed for that amount, so a relaunched task never pays more than what you accepted.

```bash
# 3,000 marble at 25 gold or less
ikabot --task=buyResources --config='{"city_id": 1111, "resource": "marble", "amount": 3000, "max_price": 25}'
# wine from one player only
ikabot --task=buyResources --config='{"city_id": 1111, "resource": "wine", "amount": 1000, "max_price": 6, "seller_player": "PlayerTwo"}'
```

Status: `Buying 3.000 marble for Alpha: waiting for free ships` while no ship is free, `Bought 400 marble for 18 gold from Shop (PlayerTwo) ---> Alpha | ...` after each purchase, and at the end `Bought 3.000 of 3.000 marble for 61.000 gold @...`, with the reason when it bought less.

## constructionList

Builds and expands the buildings of a city, one level after another, and can send the resources they lack from your other cities. An empty place gets a new building, which is then expanded up to the level asked. When it starts, the task works out what every level costs (with your research and the cost reducers of the city, also the ones it is going to expand), in the order the levels will be built, and what the city lacks for each, with the resources it has at that moment.

The game does not show the costs of the first levels of a building when the city already has another one of the same kind at a high level, e.g. a second warehouse next to one at level 43. The menu shows an estimate then (up to about 10% more than the real costs), and the task builds level 1 before anything else in the list, reads the real costs and only then sends the resources. If the city cannot pay for level 1, the resources are sent first, worked out with the estimate.

### Settings

| Setting | Type | Default | Values |
|---|---|---|---|
| `city_id` | city id | — | One of your cities. |
| `buildings` | list | — | What to build, in order. See [Buildings](#buildings). |
| `transport` | object | `null` | Where the missing resources come from, for every building: `{"origins": {"marble": [2222], "wood": [3333, 4444]}, "useFreighters": false, "useRounding": true}`. With `null`, nothing is sent. |
| `expand` | yes/no | `true` | `false` only sends the resources. |
| `order` | text | `priority` | In which order the levels are built. See [Order](#order). |

### Buildings

Each item of `buildings` is one building and the level it should reach (`upgradeTo`):

| Item | What it does |
|---|---|
| `{"position": 3, "upgradeTo": 15}` | The building at position 3 up to level 15. |
| `{"position": "townHall", "upgradeTo": 15}` | The same, by name: the technical name or the name the game shows in your language (`"Intendencia"`). With several buildings of that kind, the first one that is not already in the list. |
| `{"position": 7, "building": "museum", "upgradeTo": 5}` | Position 7 is empty: a museum is built there and expanded up to level 5. On a place that already has a building, `building` must be that building. |
| `{"building": "warehouse", "upgradeTo": 10}` | No position: the city's warehouse up to level 10. If the city has none, or all its warehouses are already in the list, a new one is built in the first free place for it. Write the item twice for two warehouses. |
| `{"building": "warehouse", "upgradeTo": 10, "new": true}` | Always builds a new warehouse, even if the city has one. |

`building` takes the technical name (`museum`), the name in the game or the building's id. A building that is already at the level is left out, so the same list works as a **template** for any city: the city ends with those buildings at those levels at least. A list where everything is done does not start.

A building can have its own `transport`, which replaces the top one for it. Only the resources that building lacks are sent, from the cities listed for each resource, in that order. `useRounding` rounds the amounts up (to 100, 500 or 1,000) without taking more than each city has; `useFreighters` sends with freighters. When resources are sent, the task waits for them before each level.

These stop the task before it starts, with an error that says why: a building that cannot be expanded that far, an unknown building (the error lists the buildings the city can build), a building that cannot go in that place (the error lists the free places for it), and a city without free places for a new one. Buildings a city can only have once are checked by the game: a second one is rejected when the task gets to it, and the task goes on with the rest.

### Order

| `order` | The levels are built |
|---|---|
| `priority` | In the order of the list: each building up to its level before the next one. |
| `time` | Shortest levels first, mixing the buildings of the list. |
| `cost` | Cheapest levels first, mixing the buildings of the list. All resources are added up: one crystal counts as one wood. |

With `time` and `cost`, the levels of one building are still built one after the other (level 3 before level 4). The task works out the order when it starts, from the levels the city has then, so a saved config keeps working while the construction goes on. The costs and the resources to send follow that order: a cost reducer (carpenter, architect, ...) only lowers the costs of the levels built after it.

### Finding a building's position

The game does not show the number of each place. Ask the task for the list: give a name that does not exist, for example `"?"`. The task does not start, and its error lists every place of the city, the empty ones with their kind (`land`, `shore`, `wall`, ...):

```bash
ikabot --task=constructionList --config='{"city_id": 1111, "buildings": [{"position": "?", "upgradeTo": 1}]}'
```
`buildings[0].position '?' is not a building of Alpha. Places: 0 = Town Hall (townHall, level 22), 1 = Trading Port (port, level 9), 2 = empty (shore), 3 = Warehouse (warehouse, level 12), 4 = empty (land), ...`

To see what the city can build, give an unknown building:

```bash
ikabot --task=constructionList --config='{"city_id": 1111, "buildings": [{"building": "?", "upgradeTo": 1}]}'
```
`buildings[0]: '?' cannot be built in Alpha. Buildings: branchOffice = Trading Post, tavern = Tavern, museum = Museum, academy = Academy, ...`

### Examples

On Windows PowerShell, put the config in a file and use `--config=@file.json` (see [Writing the config](Command-Line-Tasks#writing-the-config)).

**Expand buildings the city has:**

```bash
# the town hall to 23, then the warehouse at position 10 to 15
ikabot --task=constructionList --config='{"city_id": 1111, "buildings": [{"position": "townHall", "upgradeTo": 23}, {"position": 10, "upgradeTo": 15}]}'
```

**Build new buildings:**

```bash
# a tavern in the empty place 7, up to level 5
ikabot --task=constructionList --config='{"city_id": 1111, "buildings": [{"position": 7, "building": "tavern", "upgradeTo": 5}]}'
# a museum in the first free place, up to level 3
ikabot --task=constructionList --config='{"city_id": 1111, "buildings": [{"building": "museum", "upgradeTo": 3}]}'
```

**Send the resources the buildings lack:**

```bash
# the missing marble from 2222 and the missing wood from 3333, rounded up
ikabot --task=constructionList --config='{"city_id": 1111, "buildings": [{"position": "townHall", "upgradeTo": 23}], "transport": {"origins": {"marble": [2222], "wood": [3333]}}}'
# only send what is missing, without building
ikabot --task=constructionList --config='{"city_id": 1111, "buildings": [{"position": "townHall", "upgradeTo": 23}], "transport": {"origins": {"marble": [2222]}}, "expand": false}'
```

**Choose the order:**

```bash
# shortest levels first
ikabot --task=constructionList --config='{"city_id": 1111, "order": "time", "buildings": [{"position": "townHall", "upgradeTo": 15}, {"position": 3, "upgradeTo": 12}]}'
# cheapest levels first
ikabot --task=constructionList --config='{"city_id": 1111, "order": "cost", "buildings": [{"position": "townHall", "upgradeTo": 15}, {"position": 3, "upgradeTo": 12}]}'
```

**A template for a new city.** Several buildings to create and expand, in a file (`new_city.json`):

```json
{
  "city_id": 1111,
  "order": "time",
  "buildings": [
    {"building": "warehouse", "upgradeTo": 10},
    {"building": "warehouse", "upgradeTo": 10},
    {"building": "academy", "upgradeTo": 8},
    {"building": "tavern", "upgradeTo": 6},
    {"building": "museum", "upgradeTo": 4},
    {"building": "carpentering", "upgradeTo": 5},
    {"building": "port", "upgradeTo": 5},
    {"position": "townHall", "upgradeTo": 10}
  ],
  "transport": {"origins": {"wood": [2222], "marble": [3333], "crystal": [4444]}, "useFreighters": false}
}
```

```bash
ikabot --task=constructionList --config=@new_city.json
```

The first `warehouse` expands the warehouse of the city (or builds one), the second one builds another; the others are built in free places, or expanded if the city already has them; what is already at its level is left out.

**The same template for several cities**, one task per city (each city builds on its own) with [`--batch`](Command-Line-Tasks#starting-several-tasks) (`new_cities.json`):

```json
[
  {"task": "constructionList", "config": {"city_id": 1111, "order": "time", "buildings": [{"building": "warehouse", "upgradeTo": 10}, {"building": "academy", "upgradeTo": 8}, {"building": "tavern", "upgradeTo": 6}]}},
  {"task": "constructionList", "config": {"city_id": 5555, "order": "time", "buildings": [{"building": "warehouse", "upgradeTo": 10}, {"building": "academy", "upgradeTo": 8}, {"building": "tavern", "upgradeTo": 6}]}}
]
```

```bash
ikabot --batch=@new_cities.json
```

Do not start two construction tasks for the same city: the city builds one thing at a time, and both would wait for each other's levels.

### Status and saved config

Status: `Alpha: queued 9 upgrades | all done Nov 28 03:10` when it starts, then `Alpha: Warehouse -> level 11, ends Nov 27 21:40, all done Nov 28 03:10` for each level, and `Alpha: Museum at position 7 waits for resources` while a new building waits for its shipment.

With `CONSTRUCTION_FREE_SPEEDUP=TRUE` the times count the free speedup of the last 5 minutes of each level, with the average of the random wait before it (`SPEEDUP_RANDOMWAIT`, up to 30 seconds by default). If the game does not offer it for a level, the status shows the full time of that level.

The config the task keeps (and that [Saving the config of a running task](Command-Line-Tasks#saving-the-config-of-a-running-task) exports) has the position and the technical name of every building, and only what was left to build when it started. Relaunched later, it goes on from the levels the city has then:

```json
{"city_id": "1111", "buildings": [{"position": 5, "building": "academy", "upgradeTo": 8}, {"position": 3, "building": "warehouse", "upgradeTo": 10}], "transport": null, "expand": true, "order": "time"}
```

### From the menu

Construction list lists the places of the city by position, the empty ones included; Enter exits. Choose several, separated by commas (`7, 0, 3`). For an empty place the menu lists what can be built there (green: the city can pay for level 1), then it asks up to which level, as for the others. With two or more buildings it asks for the order:

```
In which order do you want to build the levels?
(1) In the order of the list (default)
(2) Shortest construction time first
(3) Lowest resource cost first (all resources count the same)
```

Then, for each building, it shows what it costs and lacks and asks where to bring the missing resources from, as before.

## consolidateResources

Every few hours, sends the resources above a limit from the source cities to a destination city.

| Setting | Type | Default | Values |
|---|---|---|---|
| `sourceCityIds` | list of city ids | — | The cities to send resources from. Must be your cities. The destination is removed from this list. |
| `destinationCityId` | city id | — | The city that receives the resources. Must be one of your cities. |
| `limits` | list of 5 numbers | — | How much wood, wine, marble, crystal and sulfur to keep in each source city. `-1` keeps all of that resource (nothing is sent). |
| `intervalInHours` | number | `1` | Hours between shipments. At least `1`. |
| `shipType` | number | `1` | `1` trade ships, `2` freighters, `3` both. |

If a city id is not yours, the error lists your cities with their ids:
`destinationCityId 1 is not one of your cities. Your cities: 1111 (Alpha), 2222 (Beta), ...`

```bash
# keep 100,000 wood and 50,000 marble in each source city, send everything above, every 2 hours
ikabot --task=consolidateResources --config='{"sourceCityIds": [1111, 2222], "destinationCityId": 3333, "limits": [100000, -1, 50000, -1, -1], "intervalInHours": 2}'
```

Status: `Sent 120,000 resources from Alpha, Beta -> Gamma | Total sent: 480,000 | Next shipment at ...`

## donate

Donates wood once to the saw mill or to the luxury good mine of a city's island.

| Setting | Type | Default | Values |
|---|---|---|---|
| `city_id` | city id | — | One of your cities. The wood leaves from it and goes to its island. |
| `type` | text | — | `"resource"` (the saw mill) or `"tradegood"` (the luxury good mine). |
| `amount` | number or text | — | Wood to donate, or `"all"` / `"half"` of what the city has when the task donates. |

The task does not start when the city has less wood than `amount`, or when the chosen mine is being upgraded (donations are closed then):
`the Quarry of Alpha is being upgraded (ends in 3H 20M): donations are not possible now`

```bash
# 5,000 wood to the saw mill
ikabot --task=donate --config='{"city_id": 1111, "type": "resource", "amount": 5000}'
# half of the wood of the city to the luxury good mine
ikabot --task=donate --config='{"city_id": 1111, "type": "tradegood", "amount": "half"}'
```

Status: `Donated 5.000 wood to the Saw mill from Alpha @...`.

## donationBot

Donates wood to the island's forest (sawmill) and/or trade good every few minutes.

| Setting | Type | Default | Values |
|---|---|---|---|
| `cities_dict` | object | — | What to donate in each city, by city id. The key `"all"` applies to every one of your cities; a city id next to it overrides it. Each value is `{"donation_type": ..., "percentage": ...}`. |
| `waiting_time` | number | `1440` | Minutes between donations. At least `1`. |
| `donate_method` | number | `1` | How `percentage` is read: `1` keep this percentage of the storage full and donate the rest, `2` donate this percentage of the wood produced since the last donation, `3` donate this amount of wood. |

Inside `cities_dict`:

| Setting | Values |
|---|---|
| `donation_type` | `"resource"` (or `"wood"`, `"forest"`, `"f"`), `"tradegood"` (or `"luxury"`, `"t"`), `"both"` (or `"b"`), `"none"` (or `"n"`). |
| `percentage` | Defaults to `80`, `50` or `10000` for methods `1`, `2` and `3`. Up to `100` for methods `1` and `2`. `100` with method `1`, or `0` with methods `2` and `3`, turns the donation off for that city, as in the menu. |

The city ids must be yours; the error lists your cities with their ids.

```bash
# every city donates to the forest what goes above 80% of the storage, once a day
ikabot --task=donationBot --config='{"cities_dict": {"all": {"donation_type": "resource"}}}'
# 5,000 wood every 6 hours, to both buildings, except city 2222
ikabot --task=donationBot --config='{"cities_dict": {"all": {"donation_type": "both", "percentage": 5000}, "2222": {"donation_type": "none"}}, "donate_method": 3, "waiting_time": 360}'
```

Status: `Every 1440 min, last check 14:32 | Total donated: 25000`, and `Donated: 5000 | Total: 25000 @...` right after a donation.

## distributeResources

Spreads a resource among your cities. The task works out the shipments when it starts, with the amounts of that moment, sends them and ends.

| Setting | Type | Default | Values |
|---|---|---|---|
| `resource` | text | — | `wood`, `wine`, `marble`, `crystal` or `sulfur`. |
| `mode` | text | `"even"` | `"even"`: the same amount in every city (a city whose warehouse is too small gets what fits). `"producers"`: from the cities that produce the resource to the ones that do not, all they have; with wine, the producers keep one hour of their consumption. Not for wood, which every city produces. |
| `cities_ids` | list of city ids | all your cities | The cities taking part. At least 2. |
| `useFreighters` | yes/no | `false` | Send with freighters instead of trade ships. |

With `"producers"`, at least one of the cities must produce the resource and at least one must not. When there is nothing to send, the task does not start:
`there is nothing to distribute: the cities already have about the same marble, or their ports are blockaded`

Resources already on their way are not counted: wait for the ships to arrive before distributing again.

A config saved by an older version of the menu holds the shipments worked out back then, so it is not started again: save it again from a running task, or write `resource`, `mode` and `cities_ids`.

```bash
# marble, the same amount in every city
ikabot --task=distributeResources --config='{"resource": "marble"}'
# wine from the cities that produce it to the others, with freighters
ikabot --task=distributeResources --config='{"resource": "wine", "mode": "producers", "useFreighters": true}'
# crystal between two cities
ikabot --task=distributeResources --config='{"resource": "crystal", "cities_ids": [1111, 2222]}'
```

Status: `Sending 0W, 0V, 271M, 0C, 0S | Beta ---> Alpha` while it sends, `Distributed marble in 1 shipments @2026-11-14_13-05-41` at the end.

## dumpWorld

Saves the world map to a file, to search it later from the menu (**Dump / Monitor world > Dump & Search world > Load existing dump**). The dump contains account-identifying information.

| Setting | Type | Default | Values |
|---|---|---|---|
| `shallow` | yes/no | `false` | Only the map data: done in seconds, but the dump cannot be searched by player name. A full dump visits every island and takes hours. |
| `waiting_time` | number | `1.5` | Seconds between two island requests, from `0` to `10` (the menu asks for milliseconds). |
| `coords` | `[x, y]` or `"x:y"` | whole map | Only dump the islands around this point. Not with `shallow`. |
| `radius` | number | `15` | Max distance from `coords`, from `0` to `200`. Only with `coords`. |
| `non_empty_islands` | yes/no | `false` | Only dump islands with at least one town. Not with `shallow`. |

The file is saved in `~/ikabot_world_dumps/s<world>-<lang>/` (`C:\Users\<user>\ikabot_world_dumps\...` on Windows), named after the date: `2026-11-10_11-16-07_shallow.json.gz`, or `..._partial.json.gz` for a part of the map.

```bash
# the map only, in seconds
ikabot --task=dumpWorld --config='{"shallow": true}'
# every island within 3 of 39:96, with its towns
ikabot --task=dumpWorld --config='{"coords": "39:96", "radius": 3}'
# the whole world, with towns and players (hours)
ikabot --task=dumpWorld
```

Status while it runs: `Getting island id: 4415, x: 41, y: 99 43.8%, total: 46.6%`, updated every 30 seconds. At the end, the status shows `Dumped to <file> in 66s` and the same path is sent to Telegram/Discord. The task then ends.

## loginDaily

Logs in every day: collects the daily login bonus, watches the cinetheatre videos, does the daily favour tasks and collects the ambrosia fountain in the capital. It never sleeps more than 12 hours, so the login streak is not lost.

| Setting | Type | Default | Values |
|---|---|---|---|
| `wine_city` | city id | — | The city that gets the daily bonus wine. The favour tasks are done from it. |
| `cinetheatre` | yes/no | `false` | Watch the cinetheatre videos of the wood, luxury good and favour bonuses. The bonuses count for all your cities, so there is no city to choose. |
| `favour_tasks` | list or `"all"` | `[]` | The daily favour tasks to do and collect: `resource` (collect the favour of resource tasks), `look` (look at the highscore, the shop and the inventory), `online` (stay online for 30 minutes), `complete` (complete 2/all tasks). |
| `collect_ambrosia` | yes/no | `false` | Watch the "Divine Imagination" ambrosia video. |

The city must be yours (`ikabot --cities` lists them). When the favour is full, the task sends one Telegram/Discord message and skips the favour tasks.

Configs saved before `cinetheatre` existed still work: `wood_city` or `luxury_city` turn the cinetheatre bonus on, and the city itself is not used.

```bash
# only the daily bonus
ikabot --task=loginDaily --config='{"wine_city": 1111}'
# everything
ikabot --task=loginDaily --config='{"wine_city": 1111, "cinetheatre": true, "favour_tasks": "all", "collect_ambrosia": true}'
```

Status: `Last activity @2026-11-10_09-55-12, next activity @2026-11-10_21-55-12`, or `Waiting 55s to watch video for wood bonus` while a video plays.

## modifyAcademyWorkers

Sets the scientists of the academy of your cities to a percentage of the most it takes.

| Setting | Type | Default | Values |
|---|---|---|---|
| `cities_ids` | list of city ids | all your cities | The cities to set. Each listed city must have an academy; leave it out (or `null`) for every city that has one. |
| `percentage` | number | `100` | `0` to `100` of the scientists the academy takes. |

```bash
ikabot --task=modifyAcademyWorkers --config='{"percentage": 50}'
```

Status: `Scientists set in Alpha, Beta @...`, plus the cities skipped because they have no academy.

## modifyProduction

Sets the workers of the saw mill and/or the luxury good mine of your cities to a percentage of the most they take.

| Setting | Type | Default | Values |
|---|---|---|---|
| `cities_ids` | list of city ids | all your cities | The cities to set. |
| `resources` | text | `"both"` | `"wood"` (saw mill), `"tradegood"` (luxury good mine) or `"both"`. |
| `percentage` | number | `100` | `0` to `100` of the workers the mine takes. |
| `overcharge` | yes/no | `false` | Only with `100`: also fill the overcharge. |

```bash
# every city: 100% of the workers in both mines, with overcharge
ikabot --task=modifyProduction --config='{"overcharge": true}'
# two cities: 50% in the saw mill
ikabot --task=modifyProduction --config='{"cities_ids": [1111, 2222], "resources": "wood", "percentage": 50}'
```

Status: `Production set in Alpha, Beta @...`.

## modifyTempleWorkers

Sets the priests of the temple of your cities to a percentage of the most it takes. Same settings as [modifyAcademyWorkers](#modifyacademyworkers), with temples.

```bash
ikabot --task=modifyTempleWorkers --config='{"cities_ids": [1111], "percentage": 100}'
```

Status: `Priests set in Alpha @...`.

From the menu, the three of them show each city on screen and wait for Enter at the end, as before.

## research

Conducts experiments in the academy: each one costs 300,000 crystal and gives research points, and a city can do one every 4 hours. The menu's **Study** option is not a task.

| Setting | Type | Default | Values |
|---|---|---|---|
| `cities_ids` | list of city ids | all your cities with an academy | The cities whose academy does the experiments. |
| `qty` | number | none | How many experiments to do, in the only city of `cities_ids`, one every 4 hours. The task stops earlier when the city runs out of crystal and sends a Telegram/Discord message. Leave it out to keep doing experiments in every city, waiting when a city has less than 300,000 crystal. |

The cities must be yours and have an academy. With `qty`, the city must have the crystal for at least one experiment:
`not enough crystal in Alpha for an experiment: 250.000 of 300.000`

```bash
# every 4 hours in every city with an academy, without end
ikabot --task=research
# 3 experiments in city 1111
ikabot --task=research --config='{"cities_ids": [1111], "qty": 3}'
```

Status: `Done: Alpha | No crystal: Beta (120.000) @2026-11-10_14-32-05`, or `Experiment done in Alpha @..., left = 2 time (s)` with `qty`.

## resourceTransportManager

Sends resources once or every few hours, in one of two modes:

- `"consolidate"`: from several of your cities to one city, yours or another player's.
- `"distribute"`: from one of your cities to several of your cities.

It is not in the main menu. From the menu it runs as a custom module (Options / Settings > Load custom ikabot module, with the path of `ikabot/function/resourceTransportManager.py`). A task started that way is listed as `lcm_resourceTransportManager`; the command printed when its config is saved relaunches it as it is, and `--task=resourceTransportManager` works too.

| Setting | Type | Default | Values |
|---|---|---|---|
| `mode` | text | — | `"consolidate"` or `"distribute"`. |
| `resource_config` | list of 5 amounts, or an object | — | Amounts of wood, wine, marble, crystal and sulfur (`[5000, 0, 0, 0, 0]`), or only the ones you use (`{"wood": 5000}`). What they mean depends on `send_mode`, see below. |
| `interval_hours` | number | `0` | `0` sends once and the task ends. Otherwise, hours between rounds. |
| `useFreighters` | yes/no | `false` | Send with freighters instead of trade ships. |
| `notify` | text | `"none"` | Telegram/Discord messages: `"none"`, `"start"` (when each round starts) or `"all"` (also every shipment). Other than `"none"` needs Telegram or Discord set up. |

With `"consolidate"`:

| Setting | Type | Values |
|---|---|---|
| `origin_cities` | list of city ids | The cities that send. Must be your cities. The destination is removed from this list. |
| `destination_city` | city id | The city that receives the resources. |
| `island` | island id or `"X:Y"` | Only when `destination_city` is another player's city: its island. The task checks that the city is on it. |
| `send_mode` | text | `"keep"`: each origin keeps the amount in `resource_config` and sends the rest; `0` sends all of it and `null` leaves that resource alone. `"send"`: each origin sends exactly that amount. |

With `"distribute"`:

| Setting | Type | Values |
|---|---|---|
| `origin_city` | city id | The city that sends. Must be one of your cities. |
| `destination_cities` | list of city ids | The cities that receive. Must be your cities, other than `origin_city`. Each one gets the amounts in `resource_config`. |

Fields that take several cities are lists, even with only one city: `"origin_cities": [1111]`, while `"destination_city": 3333` is a single id.

The task does not start when the config sends nothing:
`resource_config sends nothing`

```bash
# once: keep 100,000 wood in each origin and send the rest to Gamma
ikabot --task=resourceTransportManager --config='{"mode": "consolidate", "origin_cities": [1111, 2222], "destination_city": 3333, "send_mode": "keep", "resource_config": {"wood": 100000}}'
# every 6 hours: send exactly 5,000 wine to another player's city on the island at 50:60
ikabot --task=resourceTransportManager --config='{"mode": "consolidate", "origin_cities": [1111], "destination_city": 9000, "island": "50:60", "send_mode": "send", "resource_config": {"wine": 5000}, "interval_hours": 6}'
# once: 2,000 marble from Alpha to Beta and to Gamma
ikabot --task=resourceTransportManager --config='{"mode": "distribute", "origin_city": 1111, "destination_cities": [2222, 3333], "resource_config": {"marble": 2000}}'
```

Status: ` Sending 0W, 0V, 2000M, 0C, 0S | Alpha ---> Beta ` while it sends, and at the end of a one-time run `One-time shipment completed: Alpha, Beta -> Gamma` (consolidate) or `One-time distribution completed: Alpha -> Beta, Gamma` (distribute). When the game does not take a shipment yet (for example while another transport is still loading), the task waits for the closest fleet to arrive and tries again; the status keeps showing `Sending ...` meanwhile.

## searchForIslandSpaces

Watches islands and sends a Telegram/Discord message when a city appears or disappears on them, and optionally when a fight starts or stops in a city. The first search only records how the islands are; messages are sent from the second search on, when something changed.

| Setting | Type | Default | Values |
|---|---|---|---|
| `time` | number | — | Minutes between two searches. At least `3`. |
| `islandList` | list | all islands with one of your cities | Island ids or `"X:Y"` coordinates. |
| `fights` | yes/no | `false` | Also report fights. Accepts `true`/`false` or `"y"`/`"n"`. |

Needs a Telegram or Discord bot set up.

```bash
# all your islands, every 30 minutes
ikabot --task=searchForIslandSpaces --config='{"time": 30}'
# two islands by coordinates, every 3 minutes, with fights
ikabot --task=searchForIslandSpaces --config='{"time": 3, "islandList": ["50:60", "51:62"], "fights": true}'
```

Status: `Checked islands [50:60,51:62] @ 14-32-05`.

## sellResources

Sells a resource from a city with a trading post, in one of two ways:

- `"sell_to_offers"`: to other players' offers to buy in range, the best paid first. Before each sale the task reads the offers again. It ends when it sold everything, or when no offer matches any more.
- `"create_offer"`: offered for sale in your trading post at your price. When the trading post has no room for all of it, the rest is added every 2 hours as it sells. The task tells you when it was sold.

| Setting | Type | Default | Values |
|---|---|---|---|
| `mode` | text | — | `"sell_to_offers"` or `"create_offer"`. |
| `city_id` | city id | — | One of your cities with a trading post. The resource leaves from it. |
| `resource` | text or number | — | `wood`, `wine`, `marble`, `crystal` or `sulfur` (or `0` to `4`). |
| `amount` | number | — | How much to sell. The city must have it. |
| `min_price` | number | `null` | `sell_to_offers`: lowest price per unit to accept. `null` accepts any. |
| `buyers` | list of city ids | `null` | `sell_to_offers`: only the offers of these cities. `null` sells to anyone in range. |
| `price` | number | — | `create_offer`: price per unit, between the lowest and the highest the trading post accepts for that resource. |

The trading post has one offer per resource, with one amount and one price. `create_offer` adds the amount to the offer of that resource you may already have, and the new price applies to all of it. Your offers of the other resources stay as they are. When that resource has an offer to buy, the task does not start:
`Alpha has an offer to buy 2.000 wine: remove it first, the trading post has one offer per resource`

From the menu, the offers you choose are saved as `buyers`, and the lowest price among them as `min_price`.

```bash
# 3,000 wood to the offers that pay 10 gold or more
ikabot --task=sellResources --config='{"mode": "sell_to_offers", "city_id": 1111, "resource": "wood", "amount": 3000, "min_price": 10}'
# offer 5,000 marble at 18 in the trading post
ikabot --task=sellResources --config='{"mode": "create_offer", "city_id": 1111, "resource": "marble", "amount": 5000, "price": 18}'
```

Status (`sell_to_offers`): `Selling 3.000 wood from Alpha: waiting for free ships`, then `Sold 3.000 of 3.000 wood for 33.000 gold @...`, with the reason when it sold less. Status (`create_offer`): `Offered 5.000 marble at 18 in Alpha: waiting until it is sold`, and a Telegram/Discord message when it was sold.

## sendResources

Sends resources from your cities to other cities, yours or another player's. When there are not enough ships, it waits for them and sends the rest in several trips. The task ends when everything has been sent.

| Setting | Type | Default | Values |
|---|---|---|---|
| `routes` | list | — | The shipments, in order. Each one is `{"from": ..., "to": ..., "resources": ...}`, see below. |
| `useFreighters` | yes/no | `false` | Use freighters instead of trade ships. |

Inside each route:

| Setting | Values |
|---|---|
| `from` | The id of one of your cities. |
| `to` | The id of the city that receives the resources. |
| `resources` | 5 amounts in the order wood, wine, marble, crystal, sulfur (`[5000, 0, 2000, 0, 0]`), or an object with the ones to send (`{"wood": 5000, "marble": 2000}`). |
| `island` | Only when `to` is another player's city: the id of its island, or its `"X:Y"` coordinates. The task checks that the city is on that island. |

Like the menu, a city can only send what it has: the amounts of all the routes from the same city are added up and checked against its warehouse.
`Alpha has 10.000 wood, the routes send 12.000`

```bash
# 5,000 wood and 2,000 marble between two of your cities
ikabot --task=sendResources --config='{"routes": [{"from": 1111, "to": 2222, "resources": {"wood": 5000, "marble": 2000}}]}'
# wine to another player's city on the island at 50:60, with freighters
ikabot --task=sendResources --config='{"useFreighters": true, "routes": [{"from": 1111, "to": 9000, "island": "50:60", "resources": {"wine": 3000}}]}'
```

Status: ` Sending 5000W, 0V, 2000M, 0C, 0S | Alpha ---> Beta `.

## tavernManager

The tavern's equilibrium mode: while a city is growing, it serves the most wine; when the population is full, it lowers the wine to the least that keeps the satisfaction above +5. The menu's other mode (setting a fixed level) is not a task.

| Setting | Type | Default | Values |
|---|---|---|---|
| `run_hours` | number | — | Hours between checks, from `1` to `24`. `0` checks once and stops. |
| `cities_ids` | list of city ids | all your cities | The cities to check. Must be your cities. Leave it out (or `null`) for all of them; an empty list is an error. |
| `notification_mode` | number | `2` | Telegram/Discord messages: `1` every change and every error, `2` only errors, `3` none. |

The first check runs right away. Between cities the task waits a few seconds, so as not to send all the requests at once.

```bash
# all cities, every 2 hours
ikabot --task=tavernManager --config='{"run_hours": 2}'
# check once and report the changes
ikabot --task=tavernManager --config='{"run_hours": 0, "notification_mode": 1}'
```

Status: `Every 2h, last check 14:32`.

## trainArmy

Trains troops in the barracks, or ships in the shipyard, in rounds: each round starts when the previous one has finished. The same rounds can be trained in more cities and repeated. The task reads the units and their costs from the building each time.

| Setting | Type | Default | Values |
|---|---|---|---|
| `city_id` | city id | — | One of your cities with barracks (troops) or a shipyard (ships). |
| `type` | text | — | `"troops"` or `"ships"`. |
| `rounds` | list | — | One object per round with the units and their amounts, e.g. `[{"phalanx": 20, "archer": 10}, {"spearman": 50}]`. A unit can be given by its identifier (`phalanx`), its id (`303`) or its name in the game. |
| `repeat` | number | `0` | How many more times to train all the rounds. |
| `replicate_to` | list of city ids | `null` | Other cities that train the same rounds, after `city_id`. They must be your cities and have the building. |

An unknown unit lists the ones the building trains:
`rounds[0] 'catapultx' is not trained there. Units: phalanx = Hoplite (303), steamgiant = Steam Giant (308), spearman = Spearman (315), ...`

When the resources run out in a city, the task trains what they pay for, goes on with the other cities and sends a Telegram/Discord message at the end.

```bash
# 20 hoplites and 10 archers, then 50 spearmen
ikabot --task=trainArmy --config='{"city_id": 1111, "type": "troops", "rounds": [{"phalanx": 20, "archer": 10}, {"spearman": 50}]}'
# 5 ram ships in two cities, three times
ikabot --task=trainArmy --config='{"city_id": 1111, "type": "ships", "rounds": [{"ship_ram": 5}], "repeat": 2, "replicate_to": [2222]}'
```

Status: `Training troops in Alpha (1/3)` while it trains, `Trained troops in 1111, 2222 @...` at the end.

## trainSpies

Trains spies in the safehouses of your cities, so that each one has the spies you want. Each spy costs gold, from the account, and crystal, from the city that trains it. The task checks the cities right away and then every few hours, refilling the places that become free, for example spies lost on missions.

| Setting | Type | Default | Values |
|---|---|---|---|
| `run_hours` | number | — | Hours between checks, from `1` to `24`. `0` checks once and stops. |
| `cities_ids` | list of city ids | all your cities | The cities to check. Must be your cities. Cities without a safehouse are skipped. |
| `settings` | object | see below | How many spies, and what must not be spent. |
| `notification_mode` | number | `3` | Telegram/Discord messages: `1` every time spies are trained, `2` only errors, `3` none. |

Inside `settings`, every value is a whole number, `0` or more:

| Setting | Default | Values |
|---|---|---|
| `target` | `0` | Spies each city should have, counting those at home, on missions and in training. `0` fills the safehouse. With `10`, a city that has 4 trains 6 more. |
| `goldFloor` | `0` | Gold the task never spends. With `200000` and 210,000 gold in the account, it spends only 10,000. `0` may spend all of it. |
| `crystalFloor` | `0` | Crystal the task never spends in each city. `0` may spend all the crystal of the city. |
| `maxPerPass` | `100` | Most spies ordered in one check, all cities together, to spread the spending over several checks. The cities with more empty places go first. `0` is no limit. |

From the menu, the first check is done while you configure it and its results are shown; with `0` hours no task is left running. From the command line, the first check runs when the task starts.

```bash
# fill every safehouse now and every 6 hours, keeping 200,000 gold
ikabot --task=trainSpies --config='{"run_hours": 6, "settings": {"goldFloor": 200000}}'
# 10 spies in two cities, once, at most 20 per check
ikabot --task=trainSpies --config='{"run_hours": 0, "cities_ids": [1111, 2222], "settings": {"target": 10, "maxPerPass": 20}}'
```

Status: `Spies checked @2026-11-27_19-10-42` after each check.

## UpgradeUnits

Upgrades the attack or the armour of troops and ships in the workshop, up to the level you choose, one level at a time. Before each level the task reads the current one from the game, so a relaunched task goes on where it was. The workshop does one upgrade at a time; each city runs on its own.

| Setting | Type | Default | Values |
|---|---|---|---|
| `jobs` | list | — | One entry per city: `{"city_id": ..., "upgrades": [...]}`. |
| `jobs[].upgrades` | list | — | `{"unitId": ..., "upgradeType": "offensive" or "defensive", "target": level}`, done in this order. |

The cities must be yours, each one only once in `jobs`, and have a workshop. `target` can be at most the workshop's level, and never more than 25. An unknown unit lists the ones the workshop can upgrade:
`jobs[0].upgrades[0].unitId 999 cannot be upgraded in the workshop of Alpha. Units: 303 = Hoplite, 308 = Steam Giant, ..., 210 = Ram Ship`

When every upgrade has already reached its target, the task does not start:
`every upgrade is already at its target level`

When the gold or crystal for the next level is missing, that city stops and sends a Telegram/Discord message.

```bash
# hoplites' attack to level 7 in city 1111
ikabot --task=UpgradeUnits --config='{"jobs": [{"city_id": 1111, "upgrades": [{"unitId": 303, "upgradeType": "offensive", "target": 7}]}]}'
# hoplites' attack and armour in one city, ram ships' attack in another
ikabot --task=UpgradeUnits --config='{"jobs": [{"city_id": 1111, "upgrades": [{"unitId": 303, "upgradeType": "offensive", "target": 7}, {"unitId": 303, "upgradeType": "defensive", "target": 6}]}, {"city_id": 2222, "upgrades": [{"unitId": 210, "upgradeType": "offensive", "target": 4}]}]}'
```

Status: `Alpha: upgrading Hoplite (Damage) 5→6, target 7`, `Alpha: Upgrade in progress (~357m)...`, and at the end `Alpha: all workshop upgrades completed @2026-11-14_18-22-05`.

## webServer

Starts the Ikabot web server, to play through Ikabot's session from a browser.

| Setting | Type | Default | Values |
|---|---|---|---|
| `port` | number | see below | The port to listen on, from `1` to `65535`. |
| `local_network_ip` | text | detected | The local network address shown in the status, for opening the server from another device. |

Without a `port`, the server uses `IKABOT_WEB_PORT` when it holds a free port, otherwise a port derived from the account (between 43000 and 44999, the same one the menu uses). `IKABOT_WEB_PORT=ask` cannot ask from a task, so it also uses the derived port.

The task needs `flask`, and the port must be free.

```bash
ikabot --task=webServer
ikabot --task=webServer --config='{"port": 8080}'
# {"status": "error", "error": "port 8080 is already in use", "task": "webServer"}
```

Status: `running on http://127.0.0.1:43280 and http://192.168.0.10:43280`.
