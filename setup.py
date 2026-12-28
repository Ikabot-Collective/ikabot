import setuptools

from ikabot.config import IKABOT_VERSION

setuptools.setup(
    name="ikabot",
    version=IKABOT_VERSION,
    author="physics-sp",
    author_email="physics-sp@protonmail.com",
    license="MIT",
    description="An educational Python project exploring stateful async HTTP sessions, single-executor multi-account orchestration, and task automation.",
    long_description=open("README.md", "r", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    url="https://github.com/Ikabot-Collective/ikabot",
    include_package_data=True,
    package_data={"ikabot": ["assets/*.bin"]},
    packages=setuptools.find_packages(),
    python_requires=">=3.10",
    install_requires=[
        "httpx[socks]>=0.27",
        "prompt_toolkit>=3.0",
        "requests[socks]>=2.32",
        "cryptography",
        "psutil",
        "python-dotenv",
    ],
    extras_require={"webServer": ["flask"]},
    entry_points={
        "console_scripts": ["ikabot=ikabot.command_line:main"],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: MIT License",
        "Intended Audience :: Education",
        "Topic :: Education",
    ],
)
