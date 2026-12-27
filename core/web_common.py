"""Shared helpers for the serverless endpoints."""
import os
import sys

from flask import jsonify, request


def wants_json():
    if (request.args.get("format") or "").lower() in ("json", "1", "true"):
        return True
    accept = request.headers.get("Accept", "")
    if "application/json" in accept:
        return True
    return request.headers.get("X-Requested-With") == "fetch"


def json_response(payload, status=200):
    resp = jsonify(payload)
    resp.status_code = status
    return resp
