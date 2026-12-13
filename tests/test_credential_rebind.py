"""credential-rebind tests, run against the real gateway credential recovery.

    python -m unittest discover -s tests -v

Set HERMES_AGENT_PATH when Hermes lives somewhere other than ~/.hermes/hermes-agent.
They exercise ``gateway.session_policy_credentials.recover_config_secrets`` on a
throwaway profile home: a changed key is adopted, a moved endpoint and another
refusal reason still refuse, and a removed key is reported as dropped.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERMES = Path(os.environ.get("HERMES_AGENT_PATH") or Path.home() / ".hermes" / "hermes-agent")
if str(HERMES) not in sys.path:
    sys.path.insert(0, str(HERMES))
ROOT = Path(__file__).resolve().parents[1]

from agent.credential_persistence import fingerprint_secret_value  # noqa: E402
from gateway import session_persistence, session_policy_credentials as credentials  # noqa: E402
from persistence.core.errors import AuthorityRefusal  # noqa: E402

MODEL = {"provider": "custom", "base_url": "http://127.0.0.1:9/v1", "api_key": None}


def load_plugin():
    spec = importlib.util.spec_from_file_location("credential_rebind", ROOT / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakePolicy:
    """The policy fields recover_config_secrets reads."""

    def __init__(self, ref, config=None, followed=()):
        self.config_secret_ref = ref
        self.config_json = json.dumps(config if config is not None else {"model": dict(MODEL)})
        self.follows_profile = bool(followed)
        self.followed_sections = tuple(followed)


def make_ref(home, entries, profile="default"):
    source = {"home": str(home), "profile": profile, "session": "session-1", "policy": "legacy-ok",
              "entries": [[list(path), fingerprint] for path, fingerprint in entries]}
    return credentials.PREFIX + json.dumps(source, sort_keys=True)


def write_config(home, api_key):
    block = "model:\n  provider: custom\n  base_url: http://127.0.0.1:9/v1\n"
    if api_key is not None:
        block += f"  api_key: {api_key}\n"
    (home / "config.yaml").write_text(block, encoding="utf-8")


class CredentialRebindTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.plugin = load_plugin()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "profile"
        self.home.mkdir()
        write_config(self.home, "new-key")
        self.authority = SimpleNamespace(profile_id="default", _local_config_secrets={})
        self._persist = session_persistence.authority_persistence
        session_persistence.authority_persistence = lambda authority: SimpleNamespace(
            scope=SimpleNamespace(profile_dir=self.home))
        # A reference stamped before ``bound`` only carries the whole-policy hash; accept it.
        self._legacy = credentials._legacy_identities
        credentials._legacy_identities = lambda policy: {"legacy-ok"}
        self._recover = credentials.recover_config_secrets

    def tearDown(self):
        credentials.recover_config_secrets = self._recover
        credentials._legacy_identities = self._legacy
        session_persistence.authority_persistence = self._persist
        self.tmp.cleanup()

    def policy(self, profile="default"):
        return FakePolicy(make_ref(self.home, [(("model", "api_key"),
                                                fingerprint_secret_value("old-key"))], profile=profile))

    def test_changed_key_refuses_without_the_plugin(self):
        with self.assertRaises(AuthorityRefusal) as caught:
            credentials.recover_config_secrets(self.authority, self.policy())
        self.assertEqual(caught.exception.reason, "launch_credentials_unavailable")
        self.assertIn("config.yaml since this session started", caught.exception.detail)

    def test_changed_key_is_adopted_with_the_plugin(self):
        self.plugin.install(credentials)
        recovered = credentials.recover_config_secrets(self.authority, self.policy())
        self.assertEqual(recovered[("model", "api_key")], "new-key")
        self.assertEqual(recovered.dropped, ())

    def test_removed_key_is_dropped_not_refused(self):
        write_config(self.home, None)
        self.plugin.install(credentials)
        recovered = credentials.recover_config_secrets(self.authority, self.policy())
        self.assertNotIn(("model", "api_key"), recovered)
        self.assertIn(("model", "api_key"), recovered.dropped)

    def test_moved_endpoint_still_refuses(self):
        def moved(authority, policy, skip=None):
            raise AuthorityRefusal("launch_credentials_unavailable", field="model.api_key",
                                   detail="its endpoint moved in the session policy without a re-bind")
        credentials.recover_config_secrets = moved
        self.plugin.install(credentials)
        with self.assertRaises(AuthorityRefusal):
            credentials.recover_config_secrets(None, None)

    def test_other_refusal_reasons_pass_through(self):
        def invalid(authority, policy, skip=None):
            raise AuthorityRefusal("invalid_params", field="toolsets", detail="bad")
        credentials.recover_config_secrets = invalid
        self.plugin.install(credentials)
        with self.assertRaises(AuthorityRefusal) as caught:
            credentials.recover_config_secrets(None, None)
        self.assertEqual(caught.exception.reason, "invalid_params")

    def test_another_profiles_reference_is_not_adopted(self):
        self.plugin.install(credentials)
        # _check_scope refuses the foreign profile first; the plugin must not heal that.
        with self.assertRaises(AuthorityRefusal):
            credentials.recover_config_secrets(self.authority, self.policy(profile="someone-else"))


if __name__ == "__main__":
    unittest.main()
