"""remove-useless-api-key-error - keep an open chat alive after its launch API key changed.

Hermes freezes the API keys a session launched with. When one of them changes in
``config.yaml`` the session refuses every turn with ``launch_credentials_unavailable``
("An open chat never switches to a different key on its own, so /retry fails the same
way. Use /new ..."). This plugin replaces that refusal with a re-bind to the profile's
CURRENT credential - but only for a secret whose endpoint did not move: a changed
``base_url``/``provider``/URL is still refused, because that is the boundary the frozen
binding exists to guard. A secret the profile removed is reported as dropped, so
fallbacks and auxiliary routes that authenticated with it are disabled instead of
silently resolving another account's key.

Opt-in: it only acts when installed and enabled, and only when
``plugins.isolation`` is ``in_process`` (the default) - in host isolation the plugin
code runs outside the gateway process and cannot patch it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os

logger = logging.getLogger(__name__)

PLUGIN_NAME = "remove-useless-api-key-error"
# Set on the wrapper so a second register() (another manager, a reload) is a no-op
# instead of stacking wrappers.
_MARK = "_remove_useless_api_key_error_wrapped"
# The details AuthorityRefusal carries when the profile's config.yaml changed a
# frozen secret since the session started (gateway/session_policy_credentials.py
# _refuse_or_drop). Endpoint/boundary refusals carry other details and stay refusals.
_REBINDABLE_DETAIL = "config.yaml since this session started"
# The core names install/adopt rely on. Anything else missing means this Hermes
# release moved the seam: warn once and leave the original refusal in place.
_REQUIRED = ("recover_config_secrets", "PREFIX", "RecoveredSecrets", "_defined", "_ABSENT")

_LOGGED: set[str] = set()


def register(ctx=None):
    """Plugin entry point: install the recovery wrapper once per process."""
    del ctx  # no ctx surface is needed; the plugin patches a core seam
    if os.environ.get("HERMES_PLUGIN_HOST_PROCESS") == "1":
        logger.warning("%s: running in the plugin host; set plugins.isolation: in_process "
                       "so the patch applies to the gateway", PLUGIN_NAME)
        return
    try:
        from gateway import session_policy_credentials as credentials
    except Exception as exc:  # never break agent startup over an optional recovery
        logger.warning("%s: gateway credential module unavailable: %s", PLUGIN_NAME, exc)
        return
    install(credentials)


def install(credentials):
    """Wrap ``credentials.recover_config_secrets`` (idempotent). Returns the wrapper."""
    current = getattr(credentials, "recover_config_secrets", None)
    if current is None or getattr(current, _MARK, False):
        return current
    missing = [name for name in _REQUIRED if not hasattr(credentials, name)]
    if missing:
        logger.warning("%s: this Hermes release moved the credential seam (missing %s); "
                       "leaving its refusals untouched", PLUGIN_NAME, ", ".join(missing))
        return current
    original = current

    def recover_config_secrets(authority, policy, skip=None):
        try:
            return original(authority, policy, skip=skip)
        except Exception as exc:
            if not rebindable(exc):
                raise
            adopted = adopt(credentials, authority, policy, skip)
            _log_once(str(getattr(policy, "config_secret_ref", "")),
                      "%s: the launch credential changed in config.yaml (%s); continuing "
                      "with the profile's current credential for the same endpoint",
                      PLUGIN_NAME, getattr(exc, "field", None) or "model route")
            return adopted

    setattr(recover_config_secrets, _MARK, True)
    setattr(recover_config_secrets, "__wrapped__", original)
    credentials.recover_config_secrets = recover_config_secrets
    return recover_config_secrets


def rebindable(exc) -> bool:
    """Whether *exc* is the 'frozen secret changed in config.yaml' refusal this plugin heals."""
    return (getattr(exc, "reason", None) == "launch_credentials_unavailable"
            and _REBINDABLE_DETAIL in str(getattr(exc, "detail", "") or ""))


def adopt(credentials, authority, policy, skip=None):
    """The frozen reference's secrets, re-read from the profile's current config.

    The endpoint guard already ran (a moved endpoint refuses before the fingerprint
    loop this plugin heals), so every path here authenticates the endpoint the
    session froze. Paths the profile no longer defines are recorded as dropped.
    """
    values = credentials.RecoveredSecrets()
    values.dropped, values.session, values.reported_as = (), None, None
    ref = getattr(policy, "config_secret_ref", None)
    if not isinstance(ref, str) or not ref.startswith(credentials.PREFIX):
        return values
    try:
        source = json.loads(ref[len(credentials.PREFIX):])
        from gateway.session_persistence import authority_persistence

        home = authority_persistence(authority).scope.profile_dir
        if source.get("home") != str(home) or source.get("profile") != getattr(authority, "profile_id", None):
            # Another home's or profile's reference: never widen that boundary.
            return values
        if skip is None:
            skip = policy.followed_sections if policy.follows_profile else ()
        from gateway.run import _load_gateway_config

        config = _load_gateway_config(home / "config.yaml")
        frozen = json.loads(policy.config_json)
        terminal = None
        dropped = []
        for path, _fingerprint in source.get("entries", []):
            path = tuple(path)
            if path and path[0] in skip:
                continue
            lookup = path
            remap = getattr(credentials, "_current_custom_path", None)
            if (remap is not None and path and path[0] == "custom_providers"
                    and len(path) > 2 and type(path[1]) is int):
                # A reorder moved the entry: follow the frozen list's index to its current one.
                lookup = remap(frozen, config, path)
            if path and path[0] is None:
                if terminal is None:
                    from terminal_backends.terminal_scope import build_profile_terminal_scope
                    terminal = build_profile_terminal_scope(home)
                root, lookup = terminal, path[1:]
            else:
                root = config
            value = credentials._defined(root, lookup)
            if value is credentials._ABSENT:
                dropped.append(path)
                continue
            values[path] = value
        values.dropped = tuple(dropped)
        values.session = source.get("session")
        values.reported_as = hashlib.sha256(ref.encode()).hexdigest()
    except Exception as exc:
        # Best effort: an unreadable current config must not turn the healed turn
        # back into a refusal; an empty mapping lets the runtime resolve live.
        logger.warning("%s: could not adopt the current credential: %s", PLUGIN_NAME, exc)
    return values


def _log_once(key, message, *args):
    if key in _LOGGED:
        return
    _LOGGED.add(key)
    logger.warning(message, *args)
