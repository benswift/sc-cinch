"""How hard the property tests look for a counterexample.

`pytest --hypothesis-profile=search` tries new examples every time. The default
profile tries the same ones, so that a failure in CI is about the change.
"""

from hypothesis import HealthCheck, settings

settings.register_profile("same", max_examples=60, deadline=None, derandomize=True)
settings.register_profile(
    "search", max_examples=800, deadline=None, suppress_health_check=list(HealthCheck)
)
settings.load_profile("same")
