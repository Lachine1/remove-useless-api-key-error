# remove-useless-api-key-error

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that removes
the launch-credential dead end from open chats:

> This chat can't use the API key it was started with any more
> (model.api_key: changed in config.yaml since this session started), so nothing can
> run in it. An open chat never switches to a different key on its own, so /retry
> fails the same way. Use /new to start a new chat on your current key.

Hermes freezes the credentials a session launched with. When `config.yaml` changes
one of them, every turn of that chat is refused with
`launch_credentials_unavailable` until you start a new chat. This plugin heals that
one refusal instead: it re-reads the profile's current config and re-binds the
session to the current credential.

**This effectively reverts [NousResearch/hermes-agent#139615](https://github.com/NousResearch/hermes-agent/pull/139615)**
("fix(gateway): a changed config secret strands only the sessions whose route uses
it, and says which"), which made a session refuse when its own route credential
changed. (The `/new` wording above came from a later follow-up, #144032.)

## What it does, precisely

- Catches only the refusal whose detail is `changed in`/`removed from`
  `config.yaml since this session started`.
- Rebuilds the session's frozen secret map from the profile's **current**
  `config.yaml` (the same file, resolved the same way, that Hermes just compared
  against), so the chat keeps running on the key you have now.
- Keeps the endpoint guard intact: if `base_url`, `provider`, `url` or another
  endpoint field moved too, Hermes still refuses - a key is never sent to an
  endpoint it was not frozen against.
- Reports secrets the profile removed as *dropped*, so fallbacks and auxiliary
  routes that authenticated with them are disabled rather than silently resolving
  another account's key.
- Leaves every other refusal alone: another home's or profile's reference, a moved
  endpoint, `invalid_params`, and so on.

## Install

```bash
git clone https://github.com/Lachine1/remove-useless-api-key-error \
  ~/.hermes/plugins/remove-useless-api-key-error
hermes plugins enable remove-useless-api-key-error
```

Then restart the gateway (or the CLI). It is active in every new process; an
already-running gateway keeps the old behaviour until it restarts.

Requirements:

- `plugins.isolation: in_process` (the default). In `host` isolation plugin code
  runs outside the gateway process and cannot patch it; the plugin logs a warning
  and does nothing.
- A Hermes build with the frozen-config-secret recovery seam described below.

## How it works (and its one caveat)

Hermes has no public plugin hook for credential recovery, so the plugin wraps
`gateway.session_policy_credentials.recover_config_secrets` at load time
(`register(ctx)`). This is a **private seam**: a Hermes update may move it. The
plugin checks for the names it needs first, and if a release moved them it logs a
warning and leaves the original refusal untouched - it never breaks a turn it
cannot heal.

It is opt-in twice over: nothing happens unless you install and enable it, and it
only acts on the one refusal above.

## Tests

The suite runs against a real Hermes checkout:

```bash
python -m unittest discover -s tests -v
```

Set `HERMES_AGENT_PATH` when Hermes lives somewhere other than
`~/.hermes/hermes-agent`. It covers: adoption of a changed key, dropping a removed
key, a moved endpoint still refusing, another refusal reason passing through, and
another profile's reference staying refused.

## License

MIT
