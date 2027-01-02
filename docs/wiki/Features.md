# Features

Ikabot provides educational examples for account maintenance, city management, resource logistics, alerts, military actions, piracy, world tools, and utility tasks.

## Account & Session

| Feature | Description |
|---|---|
| Daily login | Logs into the account regularly and collects daily bonuses when available, including ambrosia fountain rewards. |
| Vacation mode | Enables vacation mode and closes Ikabot. |
| Ikabot Web Server | Starts a local web interface so you can play the game through Ikabot's active session. The images, styles and scripts of the game are downloaded by Ikabot, with the proxy of the account if it has one, and Gameforge's tracking script is removed from the pages. |
| Import / export cookie | Lets you reuse Ikabot cookies in your browser or another Ikabot instance. |
| Manage running tasks | Lists the running Ikabot tasks, stops them, and shows or saves their config to start them again from the [command line](Command-Line-Tasks). |
| Logs | Shows Ikabot logs and can upload them for troubleshooting. |
| Update Ikabot | Shows how to update Ikabot. |
| Exit TUI (`q`) | Closes the main menu while configured background tasks continue running. |
| Multi-Account Run (`m`) | Starts a background task in the accounts you choose. The web server, the alerts, Auto-Pirate and the shrine are set up once for all of them, and skip the accounts that already run them; each web server gets its own port. The other functions open in each account, one after another. A custom module is set up in the first account and can then start with the same options in the others, if it is written with `@configurator` and `@task`; if not, it opens in each account. |
| Stop Tasks (`x`) | Lists the running tasks shown in the main menu and stops the highlighted one, or all the ones you mark with the space bar. The list stays open until you leave it with `q`, `Esc` or `Ctrl+C`. |
| Close Ikabot completely | Stops all running tasks and accounts and closes every open Ikabot menu, after asking for confirmation. |

## City & Resources

| Feature | Description |
|---|---|
| Account status | Shows city information such as buildings, resources, wine duration, and other account data. |
| Construction list | Builds new buildings in empty places and expands buildings up to the chosen levels, in the order of the list or the shortest or cheapest levels first, and can move resources automatically from selected cities when needed. |
| Send resources | Sends resources from one city to another, including repeated trips when needed. |
| Distribute resources | Distributes resources between cities, either evenly or from producer cities to non-producer cities. |
| Consolidate resources | Moves excess resources from selected source cities into a destination city while keeping configured limits. |
| Marketplace | Buys resources from the cheapest offers first, or sells resources and keeps offers updated. |
| Donate | Donates wood manually or automatically to forests and luxury resource mines. |
| Research | Starts an available research. |

## Workers & City Layout

| Feature | Description |
|---|---|
| Set production workers | Adjusts wood and/or luxury resource workers across selected cities. |
| Set academy workers | Adjusts academy workers across selected cities. |
| Set temple workers | Adjusts temple priests across selected cities. |
| Tavern manager | Adjusts tavern wine consumption to manage city satisfaction. |
| Reorganize buildings | Reorders city buildings to match a selected template city layout. |

## Monitoring & Alerts

| Feature | Description |
|---|---|
| Attack alerts | Sends Telegram alerts when incoming attacks are detected. |
| Wine alerts | Sends Telegram alerts when a city is close to running out of wine. |
| Monitor islands | Sends alerts when cities appear or disappear on monitored islands. |
| See movements | Shows incoming and outgoing movements such as attacks and transports. |

## Military

| Feature | Description |
|---|---|
| Train army | Trains troops or fleets, including large queues and multi-step training plans. |
| Send troops / ships | Moves troops or ships between cities or gathers them in one place. |
| Upgrade army | Starts workshop upgrades for troops or ships when available. |
| Train spies | Trains spies in the safehouses once or every few hours, up to a number per city, keeping the gold and crystal you choose. |
| Attack barbarians | Runs a single barbarian attack flow. |
| Auto grind barbarians | Automates repeated barbarian attacks and can collect the resulting resources. |
| Activate miracle | Activates available miracles repeatedly when configured. |
| Activate Shrine | Manages Shrine of Olympus favor and god activation/donation flows. |

## Piracy & Captcha

| Feature | Description |
|---|---|
| Auto-Pirate | Runs piracy missions automatically and attempts captcha resolution when needed. |
| Captcha resolver configuration | Lets you choose the captcha resolver used by Auto-Pirate, such as default, custom, 9kw.eu, or Telegram. |

## World Tools

| Feature | Description |
|---|---|
| Dump & search world | Creates a world dump and lets you search it later for players, cities, islands, miracles, and resource levels. |
| Monitor islands | Watches selected islands and reports city changes. |
| Proxies | Lists all the saved emails and accounts, logged in or not, and sets the proxy of each one. The proxy of an email is used in the lobby, where it logs in, and by its accounts that do not have their own. It is also in the account manager (`a`) and in the screen to add an account, and Ikabot asks for the proxy of the email before logging in and for the one of each account before attaching it. A proxy is tested before it is saved. If it stops working, the account does not connect without it: it tries again every 5 minutes until the proxy is back, changed or removed. If only the account has a proxy, attaching it also uses that proxy in the lobby, but the login and the list of accounts do not. The blackbox token and the captcha of the login are requested to the Ikabot API without the proxy. |

## Telegram & Utilities

| Feature | Description |
|---|---|
| Telegram data | Sets or updates Telegram notification settings. |
| Message Telegram Bot | Sends a test message to the configured Telegram bot. |
| Load custom Ikabot module | Adds, removes, or runs custom Python modules from local files or URLs. Modules written for older versions still work, each one runs in its own process. |
| Developer Data | Displays troubleshooting information such as install path, API address, host, URL base, and cookies. |