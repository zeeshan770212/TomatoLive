"""The simulator's verdict must not pass a bad run."""

import pytest

from scripts.simulator import Run, Sale, parse, percentiles


def good_run() -> Run:
    run = Run(capacity=2, wanted=3)
    for n, (start, end) in enumerate([(0.0, 10.0), (5.0, 20.0), (10.0, 30.0)]):
        run.sales[f"o{n}"] = Sale(
            f"o{n}",
            {},
            assignments={f"a{n}": ("r1", start, end)},
            final={"status": "DELIVERED", "rider_id": "r1"},
        )
    run.answers["order", 201] = 3
    return run


def test_a_clean_run_passes() -> None:
    run = good_run()
    assert run.most_held() == 2  # the third order starts as the first ends
    assert run.problems() == []


@pytest.mark.parametrize(
    ("spoil", "says"),
    [
        (lambda r: r.sales["o0"].assignments.update(x=("r2", 1.0, 2.0)), "more than one rider"),
        (lambda r: r.sales["o0"].assignments.update(a0=("r1", 0.0, 12.0)), "over the limit"),
        (lambda r: r.sales["o0"].final.update(status="READY"), "not delivered"),
        (lambda r: r.sales["o0"].final.update(rider_id="r9"), "did not win"),
        (lambda r: r.sales.pop("o0"), "never created"),
        (lambda r: r.answers.update({("offers", 429): 1}), "rate limit"),
        (lambda r: r.answers.update({("offers", 503): 1}), "inside the server"),
        (lambda r: r.streams.append({"snapshot": 1, "status": 1, "eta": 1}), "never sent location"),
        (lambda r: r.failures.append("a forged payment was accepted"), "forged"),
    ],
    ids=["double", "capacity", "stuck", "wrong", "lost", "limited", "broken", "stream", "forged"],
)
def test_a_bad_run_fails(spoil, says: str) -> None:  # type: ignore[no-untyped-def]
    run = good_run()
    spoil(run)
    assert any(says in problem for problem in run.problems())


def test_profiles_and_percentiles() -> None:
    assert (parse([]).orders, parse([]).riders) == (200, 100)
    stress = parse(["--profile", "stress", "--ignore", "0.2"])
    assert (stress.orders, stress.taps, stress.ignore) == (300, 2, 0.2)
    assert percentiles([float(n) for n in range(1, 101)]) == {
        "p50": 50, "p95": 95, "p99": 99, "max": 100,
    }  # fmt: skip
    assert percentiles([]) == {}
