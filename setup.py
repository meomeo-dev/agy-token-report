from setuptools import setup, find_packages

setup(
    name="agy-token-report",
    version="0.2.0",
    packages=find_packages(),
    entry_points={
        "console_scripts": [
            "agy-token-report = agy_token_report.cli:main",
            "agy-tokens = agy_token_report.cli:main",
        ],
    },
)
