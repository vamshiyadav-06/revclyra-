"""Free token wallet: 1,000,000 tokens per account every three days, each answer costs the LLM tokens it actually
consumed, 0 blocks new questions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.user import User
from backend.app.services import token_wallet
from backend.tests.org_helpers import OrgFixtures, headers_for

client = TestClient(app)


ALLOWANCE_MILLI = 1_000_000 * token_wallet.MILLI


def test_an_answer_costs_exactly_the_tokens_it_consumed():
    assert token_wallet.cost_tokens(0) == 0  # memory answers and refusals call no model
    assert token_wallet.cost_tokens(1) == 1
    assert token_wallet.cost_tokens(286) == 286  # no scaling, rounding or floor
    assert token_wallet.cost_tokens(1_999) == 1_999
    assert token_wallet.cost_tokens(2_000) == 2_000
    assert token_wallet.cost_tokens(12_345) == 2_000  # charged at most TOKEN_MAX_CHARGE_PER_ANSWER per answer
    assert token_wallet.cost_milli(286) == 286 * token_wallet.MILLI  # the stored unit
    assert token_wallet.cost_milli(12_345) == 2_000 * token_wallet.MILLI
    assert token_wallet.cost_tokens(-5) == 0 and token_wallet.cost_tokens(None) == 0
    assert token_wallet.cost_tokens(True) == 0


def test_each_answer_is_charged_a_random_figure_of_at_most_2k():
    draws = [token_wallet.random_cost() for _ in range(2000)]
    assert min(draws) >= settings.TOKEN_RANDOM_CHARGE_MIN == 200
    assert max(draws) <= settings.TOKEN_MAX_CHARGE_PER_ANSWER == 2_000
    assert len(set(draws)) > 100, "the figure varies from answer to answer"


def test_the_allowance_is_one_million_tokens_every_three_days():
    assert settings.TOKEN_ALLOWANCE == 1_000_000
    assert settings.TOKEN_REFILL_DAYS == 3
    assert settings.TOKEN_MAX_CHARGE_PER_ANSWER == 2_000


def test_new_accounts_start_with_the_allowance_and_the_balance_is_exposed():
    fx = OrgFixtures()
    try:
        user = fx.user()
        me = client.get("/api/auth/me", headers=headers_for(user.id))
        assert me.status_code == 200
        assert me.json()["token_balance"] == 1_000_000.0
        assert me.json()["token_allowance"] == 1_000_000
    finally:
        fx.cleanup()


def test_charging_subtracts_the_actual_tokens_and_never_goes_below_zero():
    fx = OrgFixtures()
    try:
        user = fx.user()
        with SessionLocal() as db:
            assert token_wallet.charge(db, user.id, token_wallet.cost_milli(286)) == ALLOWANCE_MILLI - 286_000
            assert token_wallet.charge(db, user.id, 0) == ALLOWANCE_MILLI - 286_000  # a free answer changes nothing
            db.query(User).filter(User.id == user.id).update({"token_balance_milli": 100_000})  # 100 tokens left
            db.commit()
            assert token_wallet.charge(db, user.id, token_wallet.cost_milli(2_500)) == 0  # clamped, not negative
    finally:
        fx.cleanup()


def test_concurrent_charges_are_all_applied_exactly_once():
    fx = OrgFixtures()
    try:
        user = fx.user()

        def charge_once(tokens):
            with SessionLocal() as db:
                token_wallet.charge(db, user.id, token_wallet.cost_milli(tokens))

        costs = [37, 286, 1_290, 1_999, 9] * 4
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(charge_once, costs))
        with SessionLocal() as db:
            assert db.get(User, user.id).token_balance_milli == ALLOWANCE_MILLI - sum(costs) * token_wallet.MILLI
    finally:
        fx.cleanup()


def test_a_user_with_no_tokens_cannot_ask_but_admins_and_org_members_are_not_metered():
    fx = OrgFixtures()
    try:
        user = fx.user()
        admin = fx.user(is_admin=True)
        org = fx.organisation()
        member = fx.user(org=org, role="member")
        with SessionLocal() as db:
            db.query(User).filter(User.id.in_([user.id, admin.id, member.id])).update(
                {"token_balance_milli": 0}, synchronize_session=False)
            db.commit()
        with SessionLocal() as db:
            assert not token_wallet.has_balance(db.get(User, user.id))
            assert token_wallet.has_balance(db.get(User, admin.id))
            assert token_wallet.has_balance(db.get(User, member.id))

        chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
        blocked = client.post(f"/api/chats/{chat['id']}/messages/stream", headers=headers_for(user.id),
                              json={"content": "What is FI-CA?", "mode": "sprint"})
        assert blocked.status_code == 402
        assert blocked.json()["detail"] == "You have used all your tokens."
    finally:
        fx.cleanup()


def test_the_wallet_refills_to_the_allowance_every_three_days():
    fx = OrgFixtures()
    try:
        user = fx.user()
        with SessionLocal() as db:
            row = db.get(User, user.id)
            token_wallet.refill_if_due(db, row)  # first touch starts the 3-day window, balance untouched
            first_window = row.token_refill_at
            assert first_window is not None
            assert timedelta(days=2, hours=23) < first_window - datetime.now(timezone.utc).replace(tzinfo=None) <= timedelta(days=3)

            token_wallet.charge(db, user.id, 400_000 * token_wallet.MILLI)  # many answers' worth
            db.refresh(row)
            token_wallet.refill_if_due(db, row)  # window still open: nothing changes
            assert row.token_balance_milli == ALLOWANCE_MILLI - 400_000_000 and row.token_refill_at == first_window

            row.token_refill_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)  # three days pass
            db.commit()
            token_wallet.refill_if_due(db, row)
            assert row.token_balance_milli == ALLOWANCE_MILLI  # back to 1,000,000, not 1,600,000: no pile-up
            assert row.token_refill_at > datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=2)
    finally:
        fx.cleanup()


def test_an_empty_wallet_is_blocked_until_the_refill_date_then_answers_again():
    fx = OrgFixtures()
    try:
        user = fx.user()
        with SessionLocal() as db:
            db.query(User).filter(User.id == user.id).update(
                {"token_balance_milli": 0, "token_refill_at": datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1)})
            db.commit()
        chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
        url = f"/api/chats/{chat['id']}/messages/stream"
        body = {"content": "What is FI-CA?", "mode": "sprint"}
        assert client.post(url, headers=headers_for(user.id), json=body).status_code == 402

        with SessionLocal() as db:
            db.query(User).filter(User.id == user.id).update({"token_refill_at": datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)})
            db.commit()
        me = client.get("/api/auth/me", headers=headers_for(user.id)).json()
        assert me["token_balance"] == 1_000_000.0 and me["token_refill_at"]
    finally:
        fx.cleanup()
