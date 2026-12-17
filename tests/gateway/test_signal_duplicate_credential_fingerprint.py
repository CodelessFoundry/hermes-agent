"""Regression for t_b7cb3f88: the multiplex duplicate-credential guard (``GatewayRunner.
_adapter_credential_fingerprint`` / ``_refuse_duplicate_claim``) already parks a secondary profile's
Discord/Teams/Home Assistant adapter when it shares a bot credential with another profile — but
Signal's identity (``SIGNAL_ACCOUNT``, surfaced on the adapter as ``self.account``) was not in the
fingerprint's candidate attribute list, so two profiles holding the same Signal account both
connected and both answered every inbound DM (see t_17e86717 for the live incident: one DM fanned
out into five replies). ``SIGNAL_HTTP_URL`` is deliberately NOT part of the fingerprint — like a
Mattermost server URL, it is an endpoint, not a credential; two profiles may legitimately point at
the same signal-cli daemon address with different registered numbers.
"""

from __future__ import annotations

from types import SimpleNamespace

from gateway.run import GatewayRunner


def _signal_adapter(account: str, http_url: str = "http://127.0.0.1:8080") -> SimpleNamespace:
    """Config-shaped stand-in matching ``SignalAdapter.__init__``'s real attribute names."""
    return SimpleNamespace(account=account, http_url=http_url)


def test_signal_account_is_fingerprinted():
    fp = GatewayRunner._adapter_credential_fingerprint(_signal_adapter("+15550001111"))
    assert fp is not None


def test_two_profiles_on_the_same_signal_account_fingerprint_identically():
    fp_a = GatewayRunner._adapter_credential_fingerprint(_signal_adapter("+15550001111"))
    fp_b = GatewayRunner._adapter_credential_fingerprint(_signal_adapter("+15550001111"))
    assert fp_a == fp_b


def test_different_signal_accounts_fingerprint_differently():
    fp_a = GatewayRunner._adapter_credential_fingerprint(_signal_adapter("+15550001111"))
    fp_b = GatewayRunner._adapter_credential_fingerprint(_signal_adapter("+15550002222"))
    assert fp_a != fp_b


def test_same_account_different_http_url_still_collides():
    """The daemon endpoint is not part of the identity — only the account is."""
    fp_a = GatewayRunner._adapter_credential_fingerprint(
        _signal_adapter("+15550001111", http_url="http://127.0.0.1:8080")
    )
    fp_b = GatewayRunner._adapter_credential_fingerprint(
        _signal_adapter("+15550001111", http_url="http://127.0.0.1:9090")
    )
    assert fp_a == fp_b


def test_blank_account_is_not_discoverable():
    """An unconfigured Signal adapter (no account yet) must not fingerprint to a false claim."""
    assert GatewayRunner._adapter_credential_fingerprint(_signal_adapter("")) is None
