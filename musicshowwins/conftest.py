import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def isolate_request_budgets():
    # Django's local cache outlives the test database transaction. A previous
    # API or admin test must not spend another visitor's throttle allowance.
    cache.clear()
