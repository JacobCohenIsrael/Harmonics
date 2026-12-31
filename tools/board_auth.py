"""HTTP authorization suppliers. Configuration stores environment names, never values."""
import base64
import os
import re

from board_connections import require


def credential(variable):
    """Resolve an environment reference only at request time."""
    value = os.getenv(variable)
    require(value and value.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in value),
            "Missing or invalid host credential: " + variable)
    return value


def basic_auth(user_env, secret_env):
    def header():
        user = credential(user_env)
        require(":" not in user, "Invalid Basic username")
        pair = (user + ":" + credential(secret_env)).encode("utf-8")
        return "Basic " + base64.b64encode(pair).decode("ascii")
    return header


def bearer_auth(token_env):
    def header():
        token = credential(token_env)
        require(re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token), "Invalid bearer credential")
        return "Bearer " + token
    return header


def oauth_key_token_auth(key_env, token_env):
    """Key + delegated token header for services accepting this OAuth format."""
    def header():
        key, token = credential(key_env), credential(token_env)
        require(all(re.fullmatch(r"[A-Za-z0-9_.~-]+", v) for v in (key, token)),
                "Invalid OAuth key or token")
        return f'OAuth oauth_consumer_key="{key}", oauth_token="{token}"'
    return header
