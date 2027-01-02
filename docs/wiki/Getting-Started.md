# Install

You have several options for installing Ikabot

## Option 1: Windows binary

Download the pre-built ikabot binary for Windows from the ikabot.zip file for a specific version [here](https://github.com/Ikabot-Collective/ikabot/releases)!

## Option 2: Using pip

```
python3 -m pip install --user ikabot
```
On Linux, access the main menu with `ikabot`. On Windows, use: `python3 -m ikabot`

# Requirements

In order to install and use ikabot, ensure that Python3 and pip are installed. Additionally, on Linux, you may need to install `gcc` and `python3-dev`.

## Python3 Installation

-   **Windows:**

    -   To install Python3 on Windows, visit the [official website](https://www.python.org/downloads/windows/), or install it in the Windows App Store.

-   **Unix:**

    -   It is probably installed by default in your system.  
        To check if it is installed by default, just run `python3 --version`.  
    -   If it is not installed, visit the [official website](https://www.python.org/) 

# Notice

## Pip
It is a tool to install python packages.  
To check if it is installed by default, just run `python3 -m pip -V`.  
To install it, you must download the _get-pip.py_ file from [this page](https://pip.pypa.io/en/stable/installing/) and run `python3 get-pip.py`.  

Or, in Linux, you can just excecute:
```
curl https://bootstrap.pypa.io/get-pip.py
sudo python3 get-pip.py
rm get-pip.py
```

# Build from sources

If you want to have the latest features, install from sources:
```
git clone https://github.com/Ikabot-Collective/ikabot
cd ikabot
python3 -m pip install --user -e .
```
Any change you make to that directory now will be reflected once you run _ikabot_ using the command `python3 -m ikabot`

Alternatively, if you simply wish to install _ikabot_ from github without creating a specific directory for it and without installing git, you can do so using the following one-liner:
```
python3 -m pip install https://github.com/Ikabot-Collective/ikabot/archive/refs/heads/master.zip
```

# Uninstall

```
python3 -m pip uninstall ikabot
```

# Docker Usage

## Retrieving the Pre-built Image

To quickly use Ikabot with Docker, you can fetch the pre-built image from the GitHub Container Registry by executing the following command:

```
docker pull ghcr.io/ikabot-collective/ikabot:latest
```

## Launching the Container

Once the image is successfully pulled, initiate the Ikabot container with the following command:

```
docker run -it ghcr.io/ikabot-collective/ikabot:latest
```

## Building the Image (Optional)

If you prefer to build the Docker image yourself and stay updated with the latest changes from the repository, follow these optional steps.

1. Build the container with the command:
```
docker build -t <name> .
```
Replace <name> with the desired tag for your locally built image.

2. Run the locally built image using:
```
docker run -it <name>
```
Feel free to customize the tag name according to your preferences. This option allows you to have more control over the build process and ensures that you are using the most recent changes from the repository.

## Keeping Processes Running
In order to keep the processes running, detach from the container using `CTRL-p + CTRL-q`. If you want to reopen the menu, simply reattach to the currently running container. Although the menu may not be visible again, you can still select the request number as the processes persist in the background.


# Telegram

Some features (such as alerting attacks) are communicated to you via Telegram messages.  
Setting this up is highly recommended, since it allows you to enjoy all the functionality of _ikabot_.  
To configure this, you just need to enter the token of the Telegram bot you are going to use  

## Create your Telegram bot

You will need to create your own Telegram Bot. To do that, talk to `@BotFather` on Telegram, send `/newbot` and choose the name of your bot.  
Make sure to first talk to your new bot and type in `/start` before entering the token into _ikabot_.  
You can find more information about the bot creation process here : `https://core.telegram.org/bots#3-how-do-i-create-a-bot`

## Enter the Telegram bot's token

Once you have your new bot token, go to `Options > Notifications > Telegram > Configure Telegram data` in the main menu and enter it.  
**Do not share this token with others!**


# Pre-defined input

You can run ikabot with command line arguments to make it automatically run a task with pre-determined input.  
An example of running the login daily function with predetermined input is:  
```bash
python3 -m ikabot [email] [password] [account number] 7 0
```
Interactivity is returned to the user as soon as the list of pre-determined input arguments is exhausted, allowing _ikabot_ to be run like so:  
```bash
python3 -m ikabot [email] [password]
```
**Take into account that running _ikabot_ with pre-determined input will leave your username and password in the command line history**  
