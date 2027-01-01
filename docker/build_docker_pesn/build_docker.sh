#!/usr/bin/env bash
# builds the pesn image used by pipeline.docker_ML_pesn. needs an x86_64 host with an nvidia gpu
cd "$(dirname "$0")"
docker build -t pesn_gpu .
