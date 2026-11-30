"""SSRF host guard, password vault, and the database-connection tables."""
import sqlite3

import pytest

from server import hostguard
from server.hostguard import HostBlocked, resolve_safe
from server.store import NameTaken, Store
from server.vault import Vault, VaultError


# ---------- host guard ----------
@pytest.fixture
def dns(monkeypatch):
    """Control what DNS answers, so no real lookups happen."""
    table = {}
    monkeypatch.setattr(hostguard, "_resolve", lambda host, port: table[host])
    return table


@pytest.mark.parametrize("host", [
    "localhost", "127.0.0.1", "127.1.2.3", "10.0.0.5", "172.16.4.4", "192.168.1.10", "169.254.169.254",
    "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "fc00::1", "::ffff:10.0.0.1", "[::1]",
])
def test_internal_addresses_are_blocked(host, dns):
    dns["localhost"] = ["127.0.0.1"]
    with pytest.raises(HostBlocked):
        resolve_safe(host, 5432)


def test_public_ip_and_public_dns_are_allowed(dns):
    dns["db.example.com"] = ["93.184.216.34"]
    assert resolve_safe("93.184.216.34", 5432) == ["93.184.216.34"]
    assert resolve_safe("DB.Example.com.", 5432) == ["93.184.216.34"]          # case and trailing dot normalised


def test_hostname_with_any_private_answer_is_blocked(dns):
    dns["mixed.example.com"] = ["93.184.216.34", "10.0.0.7"]
    with pytest.raises(HostBlocked, match="private or internal"):
        resolve_safe("mixed.example.com", 5432)


def test_dns_rebinding_is_caught_on_every_resolution(dns):
    dns["rebind.example.com"] = ["93.184.216.34"]
    assert resolve_safe("rebind.example.com", 5432)                            # looks fine when saved
    dns["rebind.example.com"] = ["169.254.169.254"]                            # attacker flips the record
    with pytest.raises(HostBlocked):
        resolve_safe("rebind.example.com", 5432)                               # checked again at connect time


def test_allowlist_opens_specific_internal_hosts(dns):
    dns["db.internal"] = ["10.1.2.3"]
    with pytest.raises(HostBlocked):
        resolve_safe("db.internal", 5432)
    assert resolve_safe("db.internal", 5432, allow=["db.internal"]) == ["10.1.2.3"]
    assert resolve_safe("10.9.9.9", 5432, allow=["10.9.0.0/16"]) == ["10.9.9.9"]
    with pytest.raises(HostBlocked):
        resolve_safe("10.8.9.9", 5432, allow=["10.9.0.0/16"])                  # outside the allowed range


@pytest.mark.parametrize("host", ["", "   ", "a b", "evil.com/path", "user@host", "host#frag", "x" * 300])
def test_malformed_hosts_are_rejected(host, dns):
    with pytest.raises(HostBlocked):
        resolve_safe(host, 5432)


@pytest.mark.parametrize("port", [0, 70000, -1])
def test_bad_ports_are_rejected(port, dns):
    with pytest.raises(HostBlocked):
        resolve_safe("93.184.216.34", port)


def test_unresolvable_host_gives_a_clean_error(monkeypatch):
    def boom(host, port):
        raise OSError("no such host")
    monkeypatch.setattr(hostguard, "_resolve", boom)
    with pytest.raises(HostBlocked, match="Could not resolve"):
        resolve_safe("nope.example.com", 5432)


# ---------- vault ----------
def test_vault_roundtrip_and_ciphertext_hides_plaintext(tmp_path):
    v = Vault("a-long-random-secret-for-tests", tmp_path)
    token = v.encrypt("hunter2-password")
    assert "hunter2" not in token and v.decrypt(token) == "hunter2-password"
    assert v.encrypt("same") != v.encrypt("same")                              # random IV: ciphertexts differ


def test_wrong_secret_key_cannot_decrypt(tmp_path):
    token = Vault("secret-one-secret-one", tmp_path).encrypt("pw")
    with pytest.raises(VaultError, match="SECRET_KEY"):
        Vault("secret-two-secret-two", tmp_path).decrypt(token)


def test_dev_key_file_is_created_once_and_reused(tmp_path):
    token = Vault(None, tmp_path).encrypt("pw")
    assert (tmp_path / "secret.key").exists()
    assert Vault(None, tmp_path).decrypt(token) == "pw"                        # same file -> same key


# ---------- connection tables ----------
def make_store(tmp_path):
    s = Store(str(tmp_path / "app.db"))
    a = s.create_user("a@example.com", "h")
    b = s.create_user("b@example.com", "h")
    return s, a, b


def test_connections_are_scoped_to_their_owner(tmp_path):
    s, a, b = make_store(tmp_path)
    cid = s.add_connection(a, "warehouse", "postgres", "db.example.com", 5432, "dw", "reader", "ENC", "require")
    assert [r["name"] for r in s.list_connections(a)] == ["warehouse"]
    assert s.list_connections(b) == []
    assert s.get_connection_by_name(b, "warehouse") is None
    assert s.delete_connection(b, cid) is False                                # b cannot delete a's connection
    assert s.get_connection_by_name(a, "WAREHOUSE")["id"] == cid               # names are case-insensitive
    assert s.delete_connection(a, cid) is True


def test_connection_names_are_unique_per_user_not_globally(tmp_path):
    s, a, b = make_store(tmp_path)
    s.add_connection(a, "prod", "redshift", "h", 5439, "d", "u", "ENC", "require")
    with pytest.raises(NameTaken):
        s.add_connection(a, "prod", "postgres", "h2", 5432, "d", "u", "ENC", "require")
    s.add_connection(b, "prod", "postgres", "h2", 5432, "d", "u", "ENC", "require")   # other user: fine
    assert s.count_connections(a) == 1


def test_deleting_a_user_removes_their_connections_and_audit(tmp_path):
    s, a, _ = make_store(tmp_path)
    s.add_connection(a, "prod", "postgres", "h", 5432, "d", "u", "ENC", "require")
    s.add_audit(a, "prod", "SELECT 1", "read", "ok", 1)
    with sqlite3.connect(tmp_path / "app.db") as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("DELETE FROM users WHERE id = ?", (a,))
    assert s.list_connections(a) == [] and s.list_audit(a) == []


def test_audit_trail_records_what_ran(tmp_path):
    s, a, _ = make_store(tmp_path)
    s.add_audit(a, "prod", "DELETE FROM t", "write", "rejected")
    s.add_audit(a, "prod", "SELECT 1", "read", "ok", 1)
    rows = s.list_audit(a)
    assert [(r["sql"], r["status"]) for r in rows] == [("SELECT 1", "ok"), ("DELETE FROM t", "rejected")]
