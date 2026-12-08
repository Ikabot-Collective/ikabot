# Using Your Own API with Ikabot

Ikabot utilizes an API developed by our team for certain functionalities. We host an instance of this API and make it freely available to everyone. The source code for this API is open source and available on [our GitHub repository](https://github.com/Ikabot-Collective/IkabotAPI).

## Self-Hosting the API

It is possible to self-host the API. For more information on how to do this, please refer to the README and the wiki on the GitHub repository.

## Using Your Self-Hosted API in Ikabot

To use your own instance of the API with Ikabot, follow these steps:

1. In the root directory of Ikabot, copy the file `.env.example` and rename it to `.env`.
2. Open the `.env` file and set the environment variable `CUSTOM_API_ADDRESS` to the address of your API. For example: `http://127.0.0.1:5000`
3. Once the change is made, Ikabot will use the specified API address for its API calls.

Ensure that your API is accessible by your instance of Ikabot so that all functionalities work correctly.

**Note:** If you are using Docker to run Ikabot, you can pass the environment variable as an argument when starting the container. For example:

```bash
docker run -it -e CUSTOM_API_ADDRESS=http://127.0.0.1:5000 ikabot
```