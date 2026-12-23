import asyncio
import inspect
from pathlib import Path

import pytest

# The tests of the async hook run a pytest session of their own.
pytest_plugins = ["pytester"]

TESTS_DIR = Path(__file__).parent
CATEGORIES = {"unit", "integration", "contract"}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Lets `pytest -m unit` select by folder.
    for item in items:
        category = item.path.relative_to(TESTS_DIR).parts[0]
        if category in CATEGORIES:
            item.add_marker(category)


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
    # Runs `async def` tests without a plugin; fixtures stay synchronous.
    function = pyfuncitem.obj
    if not inspect.iscoroutinefunction(function):
        return None
    # Defaults and `mock.patch` arguments are left to the function.
    arguments = {
        name: pyfuncitem.funcargs[name]
        for name in inspect.signature(function).parameters
        if name in pyfuncitem.funcargs
    }
    asyncio.run(function(**arguments))
    return True


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # Matches `passWithNoTests` on the TypeScript side.
    if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
        session.exitstatus = pytest.ExitCode.OK
