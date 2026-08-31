import datetime as dt

from plentytour.planning.scoring import ScoreContext, customer_score
from tests.conftest import make_customer

TODAY = dt.date(2026, 9, 1)


def ctx(**kwargs) -> ScoreContext:
    return ScoreContext(today=TODAY, **kwargs)


def test_overdue_customer_scores_higher_than_upcoming():
    overdue = make_customer(1, 48.2, 16.3, last_visit=TODAY - dt.timedelta(days=60))
    fresh = make_customer(2, 48.2, 16.3, last_visit=TODAY - dt.timedelta(days=10))
    context = ctx()
    assert customer_score(overdue, TODAY, context)[0] > customer_score(fresh, TODAY, context)[0]
    assert customer_score(overdue, TODAY, context)[1] == 30


def test_rating_and_potential_increase_score():
    context = ctx(reference_potential=50000)
    a_customer = make_customer(1, 48.2, 16.3, rating="A")
    c_customer = make_customer(2, 48.2, 16.3, rating="C")
    assert customer_score(a_customer, TODAY, context)[0] > customer_score(c_customer, TODAY, context)[0]

    rich = make_customer(3, 48.2, 16.3, potential=100000)
    poor = make_customer(4, 48.2, 16.3, potential=0)
    assert customer_score(rich, TODAY, context)[0] > customer_score(poor, TODAY, context)[0]


def test_visit_too_early_is_penalised():
    customer = make_customer(1, 48.2, 16.3, last_visit=TODAY - dt.timedelta(days=2))
    context = ctx()
    score_now, overdue = customer_score(customer, TODAY, context)
    score_due, _ = customer_score(customer, TODAY + dt.timedelta(days=28), context)
    assert overdue < 0
    assert score_now < score_due


def test_must_visit_dominates():
    normal = make_customer(1, 48.2, 16.3, rating="A", last_visit=TODAY - dt.timedelta(days=40))
    must = make_customer(2, 48.2, 16.3, rating="D", must_visit=True, last_visit=TODAY)
    context = ctx()
    assert customer_score(must, TODAY, context)[0] > customer_score(normal, TODAY, context)[0]
