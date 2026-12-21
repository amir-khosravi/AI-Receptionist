# The Functions app as a container, for running it on a developer machine (compose.live.yaml).
# Azure does not use this image: `azd deploy api` ships the code to Flex Consumption.
FROM mcr.microsoft.com/azure-functions/python:4-python3.13@sha256:85b42c87076dd26174bb7c97736efec7edb6d7cbe4d6c055ce47c3156038cece

WORKDIR /home/site/wwwroot
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --target .python_packages/lib/site-packages -r requirements.txt
COPY host.json function_app.py ./
COPY receptionist ./receptionist
