"""The live servers for the tests, and how hard the property tests look for a
counterexample.

`pytest --hypothesis-profile=search` tries new examples every time. The default
profile tries the same ones, so that a failure in CI is about the change.
"""

from collections.abc import Iterator

import pytest
from hypothesis import HealthCheck, settings

from sc.live import Engine, both, jack_server
from sc.pair import Pair, reset
from sc.render import INSPECT

settings.register_profile("same", max_examples=60, deadline=None, derandomize=True)
settings.register_profile(
    "search", max_examples=800, deadline=None, suppress_health_check=list(HealthCheck)
)
settings.load_profile("same")


@pytest.fixture(scope="session")
def jack() -> Iterator[str]:
    with jack_server() as name:
        yield name


@pytest.fixture(scope="session")
def pair(jack: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pair]:
    with both(jack, tmp_path_factory.mktemp("live"), "-U", INSPECT) as engines:
        for engine in engines:
            engine.ask(("/notify", 1))
        yield engines


@pytest.fixture(scope="session")
def timed_pair(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pair]:
    """Servers for the tests of timing. With a longer period, JACK doesn't have to skip
    any when the computer is busy."""
    with jack_server(512) as jack, both(jack, tmp_path_factory.mktemp("timed")) as engines:
        yield engines


@pytest.fixture
def ours(pair: Pair) -> Engine:
    reset(pair)
    return pair[1]
