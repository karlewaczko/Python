"""Tests fuer den SPX 0DTE Flow Monitor.

Ausfuehren:  python -m unittest -v test_spx_0dte_flow_monitor
"""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

import os
import tempfile
from unittest import mock

from spx_0dte_flow_monitor import (
    NY_TZ,
    Config,
    OAuthError,
    Snapshot,
    SurgeDetector,
    TelegramNotifier,
    TokenStore,
    UWOAuth,
    _extract_rows,
    _rows_from_payload,
    aggregate_snapshots,
    diff_snapshots,
    format_alert,
    is_market_open,
    parse_tickers,
    pick_zero_dte,
    seconds_until_open,
)

# Auszug aus einer echten get_flow_per_expiry-Antwort fuer SPXW.
REAL_ROW = {
    "date": "2026-07-27",
    "ticker": "SPXW",
    "expiry": "2026-07-27",
    "call_volume": 1654863,
    "put_volume": 1673243,
    "put_premium": "1189793876.0000",
    "call_premium": "947205677.0000",
    "call_premium_bid_side": "374615130.0000",
    "put_premium_bid_side": "481403976.0000",
    "call_premium_ask_side": "362544912.0000",
    "put_premium_ask_side": "424932365.0000",
    "call_trades": 649168,
    "put_trades": 657098,
}

T0 = datetime(2026, 7, 27, 10, 0, tzinfo=NY_TZ)


def make_snapshot(t: datetime, calls: float, puts: float, *, expiry: str = "2026-07-27",
                  trading_date: str = "2026-07-27", call_prem: float = 0.0,
                  put_prem: float = 0.0, sources: tuple[str, ...] = ("SPXW",)) -> Snapshot:
    return Snapshot(
        taken_at=t,
        trading_date=trading_date,
        expiry=expiry,
        call_volume=calls,
        put_volume=puts,
        call_premium=call_prem,
        put_premium=put_prem,
        call_premium_ask=call_prem * 0.6,
        call_premium_bid=call_prem * 0.4,
        put_premium_ask=put_prem * 0.6,
        put_premium_bid=put_prem * 0.4,
        call_trades=calls / 3,
        put_trades=puts / 3,
        sources=sources,
    )


class TestParsing(unittest.TestCase):
    def test_snapshot_parses_string_premiums(self) -> None:
        snap = Snapshot.from_row(REAL_ROW, T0)
        self.assertEqual(snap.call_volume, 1654863)
        self.assertAlmostEqual(snap.call_premium, 947205677.0)
        self.assertAlmostEqual(snap.put_premium_ask, 424932365.0)
        self.assertEqual(snap.expiry, "2026-07-27")
        self.assertEqual(snap.sources, ("SPXW",))

    def test_missing_fields_default_to_zero(self) -> None:
        snap = Snapshot.from_row({"expiry": "2026-07-27", "date": "2026-07-27"}, T0)
        self.assertEqual(snap.total_volume, 0.0)
        self.assertEqual(snap.call_premium, 0.0)

    def test_rows_from_payload_unwraps_data_key(self) -> None:
        rows = _rows_from_payload({"data": [REAL_ROW], "date": "2026-07-27"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ticker"], "SPXW")

    def test_extract_rows_from_text_content(self) -> None:
        result = SimpleNamespace(
            structuredContent=None,
            content=[SimpleNamespace(text='{"data": [%s]}' % _json(REAL_ROW))],
        )
        rows = _extract_rows(result)
        self.assertEqual(rows[0]["expiry"], "2026-07-27")

    def test_extract_rows_prefers_structured_content(self) -> None:
        result = SimpleNamespace(structuredContent={"data": [REAL_ROW]}, content=[])
        self.assertEqual(len(_extract_rows(result)), 1)

    def test_parse_tickers(self) -> None:
        self.assertEqual(parse_tickers("spxw, spx"), ("SPXW", "SPX"))
        self.assertEqual(parse_tickers("SPXW,SPXW"), ("SPXW",))
        self.assertEqual(parse_tickers("  "), ())

    def test_pick_zero_dte(self) -> None:
        rows = [{"expiry": "2026-08-21"}, REAL_ROW]
        self.assertIs(pick_zero_dte(rows, "2026-07-27"), REAL_ROW)
        self.assertIsNone(pick_zero_dte(rows, "2026-07-28"))


def _json(row: dict) -> str:
    import json

    return json.dumps(row)


class TestDiff(unittest.TestCase):
    def test_delta_is_difference_of_cumulative_counters(self) -> None:
        a = make_snapshot(T0, 100_000, 90_000, call_prem=50_000_000, put_prem=40_000_000)
        b = make_snapshot(T0 + timedelta(minutes=2), 110_000, 92_000,
                          call_prem=62_000_000, put_prem=41_000_000)
        delta = diff_snapshots(a, b)
        assert delta is not None
        self.assertEqual(delta.call_volume, 10_000)
        self.assertEqual(delta.put_volume, 2_000)
        self.assertEqual(delta.total_volume, 12_000)
        self.assertAlmostEqual(delta.call_share, 10_000 / 12_000)
        self.assertAlmostEqual(delta.call_premium, 12_000_000)
        self.assertEqual(delta.elapsed_seconds, 120)

    def test_counter_reset_returns_none(self) -> None:
        a = make_snapshot(T0, 100_000, 90_000)
        b = make_snapshot(T0 + timedelta(minutes=2), 5_000, 4_000)
        self.assertIsNone(diff_snapshots(a, b))

    def test_expiry_change_returns_none(self) -> None:
        a = make_snapshot(T0, 100_000, 90_000)
        b = make_snapshot(T0 + timedelta(minutes=2), 110_000, 92_000, expiry="2026-07-28")
        self.assertIsNone(diff_snapshots(a, b))

    def test_source_change_returns_none(self) -> None:
        a = make_snapshot(T0, 100_000, 90_000, sources=("SPXW",))
        b = make_snapshot(T0 + timedelta(minutes=2), 110_000, 92_000, sources=("SPXW", "SPX"))
        self.assertIsNone(diff_snapshots(a, b))

    def test_normalized_volume_corrects_for_drift(self) -> None:
        a = make_snapshot(T0, 100_000, 100_000)
        b = make_snapshot(T0 + timedelta(minutes=4), 110_000, 110_000)
        delta = diff_snapshots(a, b)
        assert delta is not None
        # 20.000 Kontrakte in 4 Minuten entsprechen 10.000 je 2-Minuten-Fenster.
        self.assertAlmostEqual(delta.normalized_volume(120), 10_000)


class TestAggregation(unittest.TestCase):
    def test_single_snapshot_passes_through(self) -> None:
        snap = make_snapshot(T0, 10, 10)
        self.assertIs(aggregate_snapshots([snap]), snap)

    def test_multiple_series_are_summed(self) -> None:
        a = make_snapshot(T0, 100_000, 90_000, call_prem=10.0, sources=("SPXW",))
        b = make_snapshot(T0, 5_000, 4_000, call_prem=2.0, sources=("SPX",))
        merged = aggregate_snapshots([a, b])
        self.assertEqual(merged.call_volume, 105_000)
        self.assertEqual(merged.put_volume, 94_000)
        self.assertEqual(merged.call_premium, 12.0)
        self.assertEqual(merged.sources, ("SPXW", "SPX"))


def make_config(**overrides) -> Config:
    config = Config(
        poll_seconds=120,
        surge_factor=2.5,
        min_interval_volume=15_000,
        dominance_ratio=0.65,
        min_side_premium=5_000_000.0,
        baseline_window=15,
        min_baseline_samples=3,
        alert_cooldown_seconds=600,
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


class TestSurgeDetector(unittest.TestCase):
    def _feed_baseline(self, detector: SurgeDetector, start: datetime,
                       per_side: float = 8_000, steps: int = 5) -> tuple[datetime, float, float]:
        calls = puts = 500_000.0
        moment = start
        detector.update(make_snapshot(moment, calls, puts, call_prem=1e8, put_prem=1e8))
        for _ in range(steps):
            moment += timedelta(minutes=2)
            calls += per_side
            puts += per_side
            _, alert = detector.update(
                make_snapshot(moment, calls, puts, call_prem=1e8, put_prem=1e8)
            )
            self.assertIsNone(alert, "ruhiger Flow darf keinen Alarm ausloesen")
        return moment, calls, puts

    def test_no_alert_before_enough_baseline_samples(self) -> None:
        detector = SurgeDetector(make_config(min_baseline_samples=5))
        moment, calls, puts = T0, 500_000.0, 500_000.0
        detector.update(make_snapshot(moment, calls, puts))
        # Sofortige Riesenspitze - ohne Baseline trotzdem kein Alarm.
        moment += timedelta(minutes=2)
        _, alert = detector.update(
            make_snapshot(moment, calls + 400_000, puts, call_prem=9e8, put_prem=1e6)
        )
        self.assertIsNone(alert)

    def test_call_surge_triggers_alert(self) -> None:
        detector = SurgeDetector(make_config())
        moment, calls, puts = self._feed_baseline(detector, T0)

        moment += timedelta(minutes=2)
        calls += 70_000  # ~4x Baseline, 92 % Calls
        puts += 6_000
        _, alert = detector.update(
            make_snapshot(moment, calls, puts, call_prem=6e8, put_prem=2e8)
        )
        assert alert is not None
        self.assertEqual(alert.direction, "CALL")
        self.assertGreater(alert.surge_multiple, 2.5)
        self.assertGreater(alert.share, 0.65)

    def test_put_surge_triggers_alert(self) -> None:
        detector = SurgeDetector(make_config())
        moment, calls, puts = self._feed_baseline(detector, T0)

        moment += timedelta(minutes=2)
        calls += 6_000
        puts += 70_000
        _, alert = detector.update(
            make_snapshot(moment, calls, puts, call_prem=2e8, put_prem=6e8)
        )
        assert alert is not None
        self.assertEqual(alert.direction, "PUT")

    def test_surge_without_dominance_is_ignored(self) -> None:
        detector = SurgeDetector(make_config())
        moment, calls, puts = self._feed_baseline(detector, T0)

        moment += timedelta(minutes=2)
        calls += 40_000  # grosses Volumen, aber 50/50
        puts += 40_000
        _, alert = detector.update(
            make_snapshot(moment, calls, puts, call_prem=6e8, put_prem=6e8)
        )
        self.assertIsNone(alert)

    def test_dominance_without_surge_is_ignored(self) -> None:
        detector = SurgeDetector(make_config())
        moment, calls, puts = self._feed_baseline(detector, T0)

        moment += timedelta(minutes=2)
        calls += 14_000  # klar Call-lastig, aber nur ~Baseline-Niveau
        puts += 1_000
        _, alert = detector.update(
            make_snapshot(moment, calls, puts, call_prem=6e8, put_prem=1e7)
        )
        self.assertIsNone(alert)

    def test_low_premium_surge_is_ignored(self) -> None:
        detector = SurgeDetector(make_config(min_side_premium=50_000_000.0))
        moment, calls, puts = self._feed_baseline(detector, T0)

        moment += timedelta(minutes=2)
        calls += 70_000
        puts += 6_000
        _, alert = detector.update(
            make_snapshot(moment, calls, puts, call_prem=1e8 + 1_000_000, put_prem=1e8)
        )
        self.assertIsNone(alert)

    def test_cooldown_suppresses_second_alert(self) -> None:
        detector = SurgeDetector(make_config(alert_cooldown_seconds=600))
        moment, calls, puts = self._feed_baseline(detector, T0)

        moment += timedelta(minutes=2)
        calls += 70_000
        puts += 6_000
        _, first = detector.update(
            make_snapshot(moment, calls, puts, call_prem=6e8, put_prem=2e8)
        )
        self.assertIsNotNone(first)

        moment += timedelta(minutes=2)
        calls += 70_000
        puts += 6_000
        _, second = detector.update(
            make_snapshot(moment, calls, puts, call_prem=12e8, put_prem=2e8)
        )
        self.assertIsNone(second, "innerhalb des Cooldowns darf kein zweiter Alarm kommen")

    def test_alert_allowed_again_after_cooldown(self) -> None:
        detector = SurgeDetector(make_config(alert_cooldown_seconds=60))
        moment, calls, puts = self._feed_baseline(detector, T0)

        moment += timedelta(minutes=2)
        calls, puts = calls + 70_000, puts + 6_000
        _, first = detector.update(make_snapshot(moment, calls, puts, call_prem=6e8, put_prem=2e8))
        self.assertIsNotNone(first)

        for _ in range(3):  # Baseline wieder beruhigen
            moment += timedelta(minutes=2)
            calls, puts = calls + 8_000, puts + 8_000
            detector.update(make_snapshot(moment, calls, puts, call_prem=1e8, put_prem=1e8))

        moment += timedelta(minutes=2)
        calls, puts = calls + 70_000, puts + 6_000
        _, again = detector.update(make_snapshot(moment, calls, puts, call_prem=6e8, put_prem=2e8))
        self.assertIsNotNone(again)

    def test_spike_does_not_poison_its_own_baseline(self) -> None:
        detector = SurgeDetector(make_config())
        moment, calls, puts = self._feed_baseline(detector, T0)
        baseline_before = detector.baseline_value()

        moment += timedelta(minutes=2)
        _, alert = detector.update(
            make_snapshot(moment, calls + 70_000, puts + 6_000, call_prem=6e8, put_prem=2e8)
        )
        assert alert is not None and baseline_before is not None
        self.assertAlmostEqual(alert.baseline, baseline_before)

    def test_reset_clears_state(self) -> None:
        detector = SurgeDetector(make_config())
        self._feed_baseline(detector, T0)
        detector.reset("Test")
        self.assertEqual(detector.baseline_samples, 0)
        self.assertIsNone(detector.baseline_value())


class TestMarketHours(unittest.TestCase):
    def test_open_during_rth(self) -> None:
        self.assertTrue(is_market_open(datetime(2026, 7, 27, 10, 0, tzinfo=NY_TZ)))
        self.assertTrue(is_market_open(datetime(2026, 7, 27, 16, 10, tzinfo=NY_TZ)))

    def test_closed_outside_rth_and_weekends(self) -> None:
        self.assertFalse(is_market_open(datetime(2026, 7, 27, 9, 0, tzinfo=NY_TZ)))
        self.assertFalse(is_market_open(datetime(2026, 7, 27, 16, 30, tzinfo=NY_TZ)))
        self.assertFalse(is_market_open(datetime(2026, 7, 25, 12, 0, tzinfo=NY_TZ)))  # Samstag

    def test_seconds_until_open_skips_weekend(self) -> None:
        friday_evening = datetime(2026, 7, 24, 18, 0, tzinfo=NY_TZ)
        wait = seconds_until_open(friday_evening)
        target = friday_evening + timedelta(seconds=wait)
        self.assertEqual(target.weekday(), 0)  # Montag
        self.assertEqual((target.hour, target.minute), (9, 30))


class TestFormatting(unittest.TestCase):
    def test_alert_message_contains_key_figures(self) -> None:
        detector = SurgeDetector(make_config())
        moment, calls, puts = T0, 500_000.0, 500_000.0
        detector.update(make_snapshot(moment, calls, puts, call_prem=1e8, put_prem=1e8))
        for _ in range(4):
            moment += timedelta(minutes=2)
            calls, puts = calls + 8_000, puts + 8_000
            detector.update(make_snapshot(moment, calls, puts, call_prem=1e8, put_prem=1e8))

        moment += timedelta(minutes=2)
        _, alert = detector.update(
            make_snapshot(moment, calls + 70_000, puts + 6_000, call_prem=6e8, put_prem=2e8)
        )
        assert alert is not None
        message = format_alert(alert, make_config())

        self.assertIn("CALL-Dominanz", message)
        self.assertIn("0DTE", message)
        self.assertIn("SPXW", message)
        self.assertIn("Netto Ask-Bid", message)
        self.assertLess(len(message), 4096, "Telegram begrenzt Nachrichten auf 4096 Zeichen")


class TestNotifier(unittest.TestCase):
    def test_unconfigured_notifier_does_not_send(self) -> None:
        notifier = TelegramNotifier(None, None)
        self.assertFalse(notifier.configured)
        self.assertFalse(asyncio.run(notifier.send("test")))

    def test_dry_run_does_not_send(self) -> None:
        notifier = TelegramNotifier("token", "chat", dry_run=True)
        self.assertTrue(notifier.configured)
        self.assertFalse(asyncio.run(notifier.send("test")))


class TestConfigValidation(unittest.TestCase):
    def test_rejects_bad_dominance(self) -> None:
        with self.assertRaises(ValueError):
            make_config(dominance_ratio=0.4).validate()

    def test_rejects_fast_polling_in_live_mode(self) -> None:
        with self.assertRaises(ValueError):
            make_config(poll_seconds=5).validate(live=True)
        make_config(poll_seconds=5).validate(live=False)  # im Simulationsmodus erlaubt

    def test_defaults_target_spxw(self) -> None:
        self.assertEqual(Config().tickers[0], "SPXW")


PROTECTED_RESOURCE = {
    "resource": "https://mcp.unusualwhales.com",
    "authorization_servers": ["https://phx.unusualwhales.com/auth"],
    "scopes_supported": ["openid", "email", "mcp:tools", "mcp:resources"],
}
AUTH_METADATA = {
    "issuer": "https://phx.unusualwhales.com/auth",
    "authorization_endpoint": "https://unusualwhales.com/auth/authorize",
    "token_endpoint": "https://phx.unusualwhales.com/auth/token",
    "scopes_supported": ["openid", "email", "mcp:tools", "mcp:resources"],
}


class TestTokenStore(unittest.TestCase):
    def test_roundtrip_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "tokens.json")
            store = TokenStore(path)
            self.assertEqual(store.load(), {})
            store.save({"access_token": "abc", "expires_at": 123.0})
            self.assertEqual(store.load()["access_token"], "abc")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_corrupt_file_is_treated_as_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tokens.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{ kaputt")
            self.assertEqual(TokenStore(path).load(), {})


class TestOAuth(unittest.TestCase):
    def _oauth(self, tmp: str, **overrides) -> UWOAuth:
        config = Config(oauth_store=os.path.join(tmp, "tokens.json"), **overrides)
        return UWOAuth(config)

    def test_discovery_builds_rfc8414_url(self) -> None:
        """Der Pfad des Issuers gehoert hinter das well-known-Segment."""
        seen: list[str] = []

        def fake_get(url: str, timeout: float = 30.0) -> dict:
            seen.append(url)
            if url.endswith("/.well-known/oauth-protected-resource"):
                return PROTECTED_RESOURCE
            if url == (
                "https://phx.unusualwhales.com/.well-known/oauth-authorization-server/auth"
            ):
                return AUTH_METADATA
            raise RuntimeError("404")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("spx_0dte_flow_monitor._get_json", side_effect=fake_get):
                meta = self._oauth(tmp)._discover()

        self.assertEqual(meta["token_endpoint"], AUTH_METADATA["token_endpoint"])
        self.assertEqual(meta["_resource"], "https://mcp.unusualwhales.com")
        self.assertEqual(meta["_scopes"], "openid email mcp:tools mcp:resources")
        self.assertIn(
            "https://mcp.unusualwhales.com/.well-known/oauth-protected-resource", seen
        )

    def test_discovery_falls_back_to_openid_configuration(self) -> None:
        def fake_get(url: str, timeout: float = 30.0) -> dict:
            if url.endswith("/.well-known/oauth-protected-resource"):
                return PROTECTED_RESOURCE
            if url.endswith("/auth/.well-known/openid-configuration"):
                return AUTH_METADATA
            raise RuntimeError("404")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("spx_0dte_flow_monitor._get_json", side_effect=fake_get):
                meta = self._oauth(tmp)._discover()
        self.assertEqual(meta["authorization_endpoint"], AUTH_METADATA["authorization_endpoint"])

    def test_discovery_error_lists_attempts(self) -> None:
        def fake_get(url: str, timeout: float = 30.0) -> dict:
            if url.endswith("/.well-known/oauth-protected-resource"):
                return PROTECTED_RESOURCE
            raise RuntimeError("HTTP Error 403: Forbidden")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("spx_0dte_flow_monitor._get_json", side_effect=fake_get):
                with self.assertRaises(OAuthError) as ctx:
                    self._oauth(tmp)._discover()
        self.assertIn("403", str(ctx.exception))

    def test_valid_cached_token_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            oauth = self._oauth(tmp)
            oauth.store.save({
                "access_token": "cached",
                "expires_at": datetime.now().timestamp() + 3600,
            })
            self.assertEqual(asyncio.run(oauth.access_token()), "cached")

    def test_expired_token_triggers_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            oauth = self._oauth(tmp, oauth_client_id="cid")
            oauth.store.save({
                "access_token": "alt",
                "refresh_token": "r1",
                "expires_at": datetime.now().timestamp() - 10,
            })
            oauth._metadata = dict(AUTH_METADATA, _resource="r", _scopes="s")

            with mock.patch(
                "spx_0dte_flow_monitor._post_form",
                return_value={"access_token": "neu", "expires_in": 3600, "refresh_token": "r2"},
            ) as post:
                self.assertEqual(asyncio.run(oauth.access_token()), "neu")

            fields = post.call_args[0][1]
            self.assertEqual(fields["grant_type"], "refresh_token")
            self.assertEqual(fields["refresh_token"], "r1")
            self.assertEqual(oauth.store.load()["refresh_token"], "r2")

    def test_token_expiring_within_a_minute_is_renewed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            oauth = self._oauth(tmp, oauth_client_id="cid")
            oauth.store.save({
                "access_token": "fast_abgelaufen",
                "refresh_token": "r1",
                "expires_at": datetime.now().timestamp() + 30,
            })
            oauth._metadata = dict(AUTH_METADATA, _resource="r", _scopes="s")
            with mock.patch(
                "spx_0dte_flow_monitor._post_form",
                return_value={"access_token": "neu", "expires_in": 3600},
            ):
                self.assertEqual(asyncio.run(oauth.access_token()), "neu")

    def test_missing_client_id_gives_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            oauth = self._oauth(tmp)
            oauth._metadata = dict(AUTH_METADATA, _resource="r", _scopes="s")
            with self.assertRaises(OAuthError) as ctx:
                asyncio.run(oauth.access_token())
        message = str(ctx.exception)
        self.assertIn("UW_OAUTH_CLIENT_ID", message)
        self.assertIn("UW_MCP_TOKEN", message)

    def test_failed_refresh_falls_back_to_full_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            oauth = self._oauth(tmp)  # ohne client_id -> voller Flow scheitert sichtbar
            oauth.store.save({
                "access_token": "alt",
                "refresh_token": "kaputt",
                "expires_at": datetime.now().timestamp() - 10,
            })
            oauth._metadata = dict(AUTH_METADATA, _resource="r", _scopes="s")
            with mock.patch(
                "spx_0dte_flow_monitor._post_form", side_effect=OAuthError("invalid_grant")
            ):
                with self.assertRaises(OAuthError) as ctx:
                    asyncio.run(oauth.access_token())
        self.assertIn("UW_OAUTH_CLIENT_ID", str(ctx.exception))

    def test_store_tokens_rejects_response_without_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OAuthError):
                self._oauth(tmp)._store_tokens({"error": "invalid_client"})


if __name__ == "__main__":
    unittest.main()
