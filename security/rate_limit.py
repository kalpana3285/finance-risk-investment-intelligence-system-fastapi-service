"""Shared SlowAPI limiter for request-scoped endpoint rate limits."""

from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address)
