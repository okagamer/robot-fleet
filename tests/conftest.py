import pytest_asyncio

from tests.support import CoordinationHarness


@pytest_asyncio.fixture
async def fleet():
    harness = CoordinationHarness()
    yield harness
    await harness.network.close()
